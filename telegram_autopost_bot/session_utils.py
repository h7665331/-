from __future__ import annotations

import base64
import ipaddress
import os
import shutil
import sqlite3
import struct
import zipfile
from typing import Optional

from telethon import TelegramClient
from telethon.sessions import StringSession


# خريطة مراكز البيانات الأساسية في تليجرام (DC -> IP)
_DC_IPV4: dict[int, str] = {
    1: "149.154.175.53",
    2: "149.154.167.51",
    3: "149.154.175.100",
    4: "149.154.167.91",
    5: "91.108.56.130",
}


def pyrogram_to_telethon_session(pyro_session: str) -> str:
    """
    تحويل Pyrogram String Session (v1 أو v2) إلى Telethon StringSession بدون مكتبات خارجية.
    """
    raw = pyro_session.strip()
    padding = "=" * (-len(raw) % 4)
    data = base64.urlsafe_b64decode(raw + padding)

    # Pyrogram v2: >BI?256sQ?  (length = 271 bytes)
    if len(data) == 271:
        dc_id, _api_id, _test_mode, auth_key, _user_id, _is_bot = struct.unpack(
            ">BI?256sQ?", data
        )
    # Pyrogram v1 (351 bytes or 356 bytes)
    elif len(data) == 351:
        dc_id, _test_mode, auth_key, _user_id, _is_bot = struct.unpack(
            ">B?256sI?", data
        )
    elif len(data) == 356:
        dc_id, _api_id, _test_mode, auth_key, _user_id, _is_bot = struct.unpack(
            ">BI?256sI?", data
        )
    elif len(data) == 267:
        dc_id, _test_mode, auth_key, _user_id, _is_bot = struct.unpack(
            ">B?256sQ?", data
        )
    else:
        raise ValueError(f"صيغة كود جلسة Pyrogram غير معروفة (طول البايتات: {len(data)}).")

    ip = _DC_IPV4.get(dc_id)
    if not ip:
        raise ValueError(f"DC ID غير مدعوم: {dc_id}")

    ip_bytes = ipaddress.IPv4Address(ip).packed
    port = 443
    # Telethon StringSession v1: '1' + base64(dc_id(1) + ipv4(4) + port(2) + auth_key(256))
    packed = struct.pack(">B4sH256s", dc_id, ip_bytes, port, auth_key)
    return "1" + base64.urlsafe_b64encode(packed).decode("ascii")


def sqlite_session_to_string(session_file_path: str) -> str:
    """
    قراءة ملف .session الخاص بـ Telethon وتحويله مباشرة إلى StringSession.
    """
    if not os.path.isfile(session_file_path):
        raise FileNotFoundError("ملف الجلسة غير موجود.")

    conn = sqlite3.connect(session_file_path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT dc_id, server_address, port, auth_key FROM sessions LIMIT 1")
        row = cur.fetchone()
        if not row:
            raise ValueError("ملف .session لا يحتوي على بيانات جلسة صالحة.")
        dc_id, server_address, port, auth_key = row
        if not auth_key or len(auth_key) != 256:
            raise ValueError("مفتاح المصادقة (auth_key) غير صالح في ملف الجلسة.")
        ip_bytes = ipaddress.IPv4Address(server_address).packed
        packed = struct.pack(">B4sH256s", int(dc_id), ip_bytes, int(port), auth_key)
        return "1" + base64.urlsafe_b64encode(packed).decode("ascii")
    finally:
        conn.close()


async def tdata_zip_to_telethon_session(
    zip_path: str,
    extract_dir: str,
    api_id: int,
    api_hash: str,
) -> str:
    """
    فك ضغط أرشيف tdata وتحويله إلى Telethon StringSession باستخدام opentele (إن كانت مثبتة).
    """
    os.makedirs(extract_dir, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)

    tdata_path: Optional[str] = None
    for root, dirs, _files in os.walk(extract_dir):
        if os.path.basename(root).lower() == "tdata":
            tdata_path = root
            break
        if "tdata" in [d.lower() for d in dirs]:
            for d in dirs:
                if d.lower() == "tdata":
                    tdata_path = os.path.join(root, d)
                    break
            break

    if not tdata_path:
        # ربما الأرشيف يحتوي على ملفات tdata مباشرة في الجذر
        tdata_path = extract_dir

    try:
        from opentele.td import TDesktop  # type: ignore
        from opentele.api import UseCurrentSession  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "تحويل جلسات tdata يحتاج تثبيت مكتبة opentele على السيرفر: pip install opentele"
        ) from exc

    try:
        tdesk = TDesktop(tdata_path)
        if not tdesk.isLoaded():
            raise ValueError("تعذر قراءة مجلد tdata. تأكد من أن الملف مضغوط بشكل صحيح.")
        temp_session_file = os.path.join(extract_dir, "converted_tmp.session")
        client = await tdesk.ToTelethon(session=temp_session_file, flag=UseCurrentSession)
        await client.connect()
        try:
            session_str = StringSession.save(client.session)
        finally:
            await client.disconnect()
        if not session_str:
            session_str = sqlite_session_to_string(temp_session_file)
        return session_str
    finally:
        shutil.rmtree(extract_dir, ignore_errors=True)


def detect_and_normalize_session(raw_code: str) -> str:
    """
    يكتشف تلقائيًا هل النص Telethon StringSession أم Pyrogram StringSession ويُرجع Telethon StringSession.
    """
    code = raw_code.strip()
    if code.startswith("1") and len(code) >= 340:
        # تحقق من صلاحية Telethon StringSession
        _ = StringSession(code)
        return code
    return pyrogram_to_telethon_session(code)


async def verify_telethon_session(
    session_str: str,
    api_id: int,
    api_hash: str,
) -> dict[str, str | int | None]:
    """
    يتحقق من صلاحية الجلسة ويجلب بيانات الحساب الأساسية.
    """
    client = TelegramClient(StringSession(session_str), api_id, api_hash)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise ValueError("الجلسة غير مسجلة أو منتهية الصلاحية.")
        me = await client.get_me()
        return {
            "tg_user_id": me.id,
            "phone": getattr(me, "phone", None) or "",
            "first_name": getattr(me, "first_name", None) or "",
            "last_name": getattr(me, "last_name", None) or "",
            "username": getattr(me, "username", None) or "",
        }
    finally:
        await client.disconnect()
