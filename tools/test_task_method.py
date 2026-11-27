# -*- coding: utf-8 -*-
"""
tools/test_task_method.py — أداة تجربة واختبار دوال المهام مباشرةً على السيرفر (Live Gate)
═══════════════════════════════════════════════════════════════════════════════════════

أداة لاختبار أي دالة أو خاصية في BaseTask / المهام (مثل ensure_resources, get_vip_info,
get_castle_coords, get_available_troops, get_ctrl, إلخ) على أي قلعة من database/session_cache.json
بالاتصال المباشر مع السيرفر فقط وعرض مخرجاتها فوراً.

أمثلة الاستخدام:
  1. تجربة ensure_resources (فتح 1,000 خشب):
     python tools/test_task_method.py shook123 ensure_resources --arg '{"wood":1000}'

  2. تجربة ensure_resources مع فحص الرصيد المسبق (check_balance=True):
     python tools/test_task_method.py shook123 ensure_resources --kwargs '{"requirements":{"wood":1000},"multiplier":1,"check_balance":true}'

  3. فحص VIP أو مستوى القلعة أو متحكم من الذاكرة الحية:
     python tools/test_task_method.py shook123 get_vip_info
     python tools/test_task_method.py shook123 get_ctrl --arg cityCtrl
     python tools/test_task_method.py shook123 get_backpack_item_count --arg 100201

  4. استعراض الحسابات أو الدوال المتاحة:
     python tools/test_task_method.py --list-accounts
     python tools/test_task_method.py --list-methods


     python tools/test_task_method.py jzarco.all@gmail.com ensure_resources --arg '{"food":1000000}'


"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import logging
import os
import re
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ضبط المسار الرئيسي للمشروع
WORKSPACE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if WORKSPACE_DIR not in sys.path:
    sys.path.insert(0, WORKSPACE_DIR)

CACHE_FILE = os.path.join(WORKSPACE_DIR, "database", "session_cache.json")

from game_client import GameConnection, AccountSession
from tasks.stronghold import StrongholdTask


def load_session_accounts() -> Dict[str, Dict[str, Any]]:
    """تحميل حسابات الجلسات من session_cache.json"""
    if not os.path.exists(CACHE_FILE):
        print(f"❌ لم يتم العثور على ملف الجلسات: {CACHE_FILE}")
        sys.exit(1)

    with open(CACHE_FILE, "r", encoding="utf-8") as f:
        cache = json.load(f)

    return cache.get("accounts", {})


def find_matching_account(query: str, accounts: Dict[str, Dict[str, Any]]) -> Optional[Tuple[str, Dict[str, Any]]]:
    """البحث عن حساب بالبريد الكامل أو جزء منه"""
    q_lower = query.lower().strip()
    for email, info in accounts.items():
        if email.lower() == q_lower:
            return email, info

    matches = [(email, info) for email, info in accounts.items() if q_lower in email.lower()]
    if len(matches) == 1:
        return matches[0]
    elif len(matches) > 1:
        print(f"⚠️ وُجد أكثر من حساب يطابق '{query}':")
        for em, _ in matches[:10]:
            print(f"   - {em}")
        print("يرجى تحديد البريد بدقة أكبر.")
        return None

    return None


def get_available_methods(cls: Any) -> List[str]:
    """استخراج الدوال والخصائص العامة المتاحة في الكلاس"""
    methods = []
    for name in dir(cls):
        if name.startswith("_"):
            continue
        attr = getattr(cls, name, None)
        if callable(attr) or isinstance(attr, property):
            methods.append(name)

    extra_useful = [
        "ensure_resources",
        "get_ctrl",
        "get_vip_info",
        "vip_level",
        "is_vip_active",
        "castle_level",
        "resources",
        "get_backpack_item_count",
        "get_castle_coords",
        "get_kingdom_id",
        "get_available_troops",
        "get_max_marches_capacity",
        "get_active_marches_count",
        "get_available_marches_count",
        "get_formation",
        "get_combat_heroes",
        "select_combat_pet",
        "get_rune_pages",
        "get_march_army",
    ]
    for m in extra_useful:
        if hasattr(cls, m) and m not in methods:
            methods.append(m)
    return sorted(methods)


def _parse_relaxed_json(raw: str) -> Any:
    """
    تحليل JSON مع دعم صيغة Windows PowerShell التي تحذف الاقتباسات المزدوجة
    مثل: {wood:1000000} أو {requirements:{wood:1000},check_balance:true}
    وكذلك صيغة key=value مثل: wood=1000000 أو wood=1000,food=500.
    """
    s = raw.strip()
    try:
        return json.loads(s)
    except Exception:
        pass

    # إصلاح المفاتيح والقيم النصية غير المقتبسة داخل كائنات/مصفوفات JSON (بسبب تجريد PowerShell لـ ")
    if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
        fixed = re.sub(r'([{\[,]\s*)([A-Za-z0-9_\u0600-\u06FF][A-Za-z0-9_\u0600-\u06FF-]*)(\s*:)', r'\1"\2"\3', s)
        fixed = re.sub(
            r'(:\s*)([A-Za-z_\u0600-\u06FF][A-Za-z0-9_\u0600-\u06FF-]*)(\s*[,}\]])',
            lambda m: m.group(0) if m.group(2).lower() in ("true", "false", "null") else f'{m.group(1)}"{m.group(2)}"{m.group(3)}',
            fixed,
        )
        try:
            return json.loads(fixed)
        except Exception:
            pass

    # دعم صيغة مختصرة مثل: wood=1000000 أو wood=1000,food=500
    if "=" in s and not s.startswith(("{", "[")):
        out: Dict[str, Any] = {}
        ok = True
        for part in s.split(","):
            if "=" not in part:
                ok = False
                break
            k, v = part.split("=", 1)
            k = k.strip().strip("'\"")
            v = v.strip()
            if not k:
                ok = False
                break
            out[k] = _parse_relaxed_json(v)
        if ok and out:
            return out

    return raw


def _parse_cli_value(raw: str) -> Any:
    """تحليل قيمة معامل من سطر الأوامر (يدعم JSON القياسي وصيغة PowerShell المختصرة)."""
    return _parse_relaxed_json(raw)


async def run_test(
    account_email: str,
    account_info: Dict[str, Any],
    method_name: str,
    call_args: Optional[List[Any]] = None,
    call_kwargs: Optional[Dict[str, Any]] = None,
):
    """تنفيذ تجربة الدالة مباشرةً على السيرفر الحي (Live Gate) وعرض النتائج"""
    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    call_args = list(call_args or [])
    call_kwargs = dict(call_kwargs or {})

    print("=" * 70)
    print(f"🏰 الحساب المستهدف : {account_email}")
    print(f"⚙️  الدالة المطلوبة : {method_name}")
    if call_args or call_kwargs:
        print(f"🧩 المعاملات      : args={call_args} | kwargs={call_kwargs}")
    print("🌐 وضع التشغيل    : 🟢 مباشر مع السيرفر (Live Gate)")
    print("=" * 70)

    account_sess = AccountSession(
        email=account_email,
        user_id=account_info["userId"],
        session_id=account_info["sessionId"],
    )
    print("⏳ جاري تسجيل الدخول والاتصال بـ Gate السيرفر...")
    conn = GameConnection(account_sess)

    try:
        connected = await asyncio.wait_for(conn.connect(), timeout=15.0)
        if not connected:
            print("❌ فشل الاتصال بـ Gate السيرفر!")
            return

        print(f"✅ تم الاتصال بنجاح بـ Gate السيرفر! UID: {conn.uid}")
        print("⏳ بانتظار جاهزية الذاكرة الحية من السيرفر (init_data)...")
        await conn.wait_for_memory_ready(timeout=15.0)
        synced_count = len(getattr(conn, "init_data", {}))
        print(f"📦 تم استلام حزم السيرفر: {synced_count} متحكم في الذاكرة الحية.")

        task = StrongholdTask(conn, config={})

        if not hasattr(task, method_name):
            print(f"❌ الدالة أو الخاصية '{method_name}' غير موجودة في الكائن!")
            print("💡 استخدم `--list-methods` لعرض جميع الدوال المتاحة.")
            return

        target_attr = getattr(task, method_name)

        print(f"\n🚀 جاري تشغيل `{method_name}`...")
        start_t = time.perf_counter()
        if inspect.iscoroutinefunction(target_attr):
            res = await target_attr(*call_args, **call_kwargs)
        elif callable(target_attr):
            res = target_attr(*call_args, **call_kwargs)
            if inspect.isawaitable(res):
                res = await res
        else:
            res = target_attr

        elapsed_ms = (time.perf_counter() - start_t) * 1000

        print("\n" + "─" * 70)
        print(f"📊 [نتيجة التنفيذ] (استغرق: {elapsed_ms:.2f}ms)")
        print(f"📌 نوع القيمة المرجعة: {type(res).__name__}")
        print("─" * 70)

        if isinstance(res, dict):
            print(f"🔢 إجمالي المفاتيح: {len(res)}")
            if res:
                try:
                    print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
                except Exception:
                    for k, v in list(res.items())[:30]:
                        print(f"   • {k}: {v}")
                    if len(res) > 30:
                        print(f"   ... ({len(res) - 30} عناصر أخرى)")
            else:
                print("   (قاموس فارغ: {})")
        elif isinstance(res, (list, tuple, set)):
            print(f"🔢 إجمالي العناصر: {len(res)}")
            print(f"   {res}")
        else:
            print(f"👉 القيمة: {res}")

        print("─" * 70)

    except Exception as e:
        print(f"\n❌ حدث خطأ أثناء التنفيذ: {e}")
        import traceback
        traceback.print_exc()
    finally:
        if conn and hasattr(conn, "close"):
            try:
                await conn.close()
            except Exception:
                pass


def main():
    parser = argparse.ArgumentParser(
        description="أداة تجربة واختبار دوال المهام مباشرةً على السيرفر (Live Gate)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("account", nargs="?", help="البريد الإلكتروني أو جزء منه (مثل: shook123)")
    parser.add_argument("method", nargs="?", help="اسم الدالة أو الخاصية المراد تجربتها (مثل: ensure_resources)")
    parser.add_argument("-a", "--acc", dest="account_flag", help="تحديد الحساب عبر خيار")
    parser.add_argument("-m", "--method", dest="method_flag", help="تحديد الدالة عبر خيار")
    parser.add_argument(
        "--arg",
        action="append",
        default=[],
        help="معامل موضعي مفرد (قابل للتكرار، يحلل JSON تلقائياً مثل: --arg '{\"wood\":1000}')",
    )
    parser.add_argument(
        "--args",
        dest="args_json",
        help="قائمة معاملات موضعية بصيغة JSON (مثل: --args '[{\"wood\":1000}, 1]')",
    )
    parser.add_argument(
        "--kwargs",
        dest="kwargs_json",
        help="قاموس معاملات مسمّاة بصيغة JSON (مثل: --kwargs '{\"requirements\":{\"wood\":1000},\"check_balance\":true}')",
    )
    parser.add_argument("--list-accounts", action="store_true", help="عرض قائمة بجميع الحسابات المتاحة في الكاش")
    parser.add_argument("--list-methods", action="store_true", help="عرض قائمة بالدوال والخصائص المتاحة للتجربة")

    args = parser.parse_args()
    accounts = load_session_accounts()

    if args.list_accounts:
        print(f"\n📋 الحسابات المتاحة في {CACHE_FILE} (الإجمالي: {len(accounts)}):")
        print("─" * 60)
        for i, (em, info) in enumerate(accounts.items(), 1):
            source = info.get("source", "unknown")
            print(f"{i:2d}. {em:<35} | {source}")
        print("─" * 60)
        return

    if args.list_methods:
        print("\n📋 الدوال والخصائص المتاحة للاختبار المباشر (Live):")
        print("─" * 60)
        for m in get_available_methods(StrongholdTask):
            doc = inspect.getdoc(getattr(StrongholdTask, m, None)) or ""
            first_line = doc.splitlines()[0] if doc else "دالة/خاصية مساعدة"
            print(f"• {m:<30} ➔ {first_line}")
        print("─" * 60)
        return

    account_query = args.account or args.account_flag
    method_name = args.method or args.method_flag

    if not account_query:
        print("⚠️ يرجى تحديد الحساب المطلوب.")
        print("مثال: python tools/test_task_method.py shook123 get_vip_info")
        print("أو اعرض الحسابات عبر: python tools/test_task_method.py --list-accounts")
        return

    if not method_name:
        print("⚠️ يرجى تحديد اسم الدالة المراد تجربتها.")
        print(f"مثال: python tools/test_task_method.py {account_query} ensure_resources --arg '{{\"wood\":1000}}'")
        print("أو اعرض الدوال عبر: python tools/test_task_method.py --list-methods")
        return

    call_args: List[Any] = []
    if args.args_json:
        parsed_args = _parse_relaxed_json(args.args_json)
        if not isinstance(parsed_args, list):
            print("❌ يجب أن يكون `--args` مصفوفة JSON مثل: '[\"cityCtrl\"]'")
            return
        call_args.extend(parsed_args)

    for raw_arg in args.arg:
        call_args.append(_parse_cli_value(raw_arg))

    call_kwargs: Dict[str, Any] = {}
    if args.kwargs_json:
        parsed_kw = _parse_relaxed_json(args.kwargs_json)
        if not isinstance(parsed_kw, dict):
            print("❌ يجب أن يكون `--kwargs` كائن JSON مثل: '{\"multiplier\":1}'")
            return
        call_kwargs.update(parsed_kw)

    match = find_matching_account(account_query, accounts)
    if not match:
        print(f"❌ لم يتم العثور على حساب يطابق '{account_query}' في session_cache.json!")
        return

    email, info = match
    asyncio.run(run_test(email, info, method_name, call_args=call_args, call_kwargs=call_kwargs))


if __name__ == "__main__":
    main()
