import asyncio
import base64
import hashlib
import os
import re
import time
from threading import Lock
from flask import Flask, Response, jsonify, redirect, request, session
from telethon import TelegramClient
from telethon.errors import (
    ApiIdInvalidError,
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberInvalidError,
    SessionPasswordNeededError,
)
from telethon.sessions import StringSession
from telethon.tl.functions.users import GetFullUserRequest

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "tool-telegram-vip-secret-2026")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SESSIONS_DIR = os.path.join(BASE_DIR, "sessions")
os.makedirs(SESSIONS_DIR, exist_ok=True)

# Bộ nhớ tạm lưu trạng thái OTP và cache thông tin acc
pending_auth = {}
account_cache = {}
cache_lock = Lock()
CACHE_TTL_SECONDS = 120


def run_async_timeout(coro, timeout: float = 12.0):
    async def _runner():
        return await asyncio.wait_for(coro, timeout=timeout)

    return asyncio.run(_runner())


def normalize_phone(raw: str) -> str:
    cleaned = re.sub(r"[^\d+]", "", str(raw or ""))
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    if re.fullmatch(r"0\d{8,11}", cleaned):
        cleaned = "+84" + cleaned[1:]
    if not cleaned.startswith("+") and re.fullmatch(r"\d{9,15}", cleaned):
        cleaned = "+" + cleaned
    return cleaned


def session_file_path(phone: str) -> str:
    safe = re.sub(r"[^\d]", "", phone or "unknown")
    digest = hashlib.sha256((phone or "").encode("utf-8")).hexdigest()[:10]
    return os.path.join(SESSIONS_DIR, f"tg_{safe}_{digest}.session")


def save_session_disk(phone: str, api_id: int, api_hash: str, string_session: str) -> None:
    path = session_file_path(phone)
    payload = f"{api_id}|{api_hash}|{string_session}".encode("utf-8")
    with open(path, "wb") as f:
        f.write(base64.b64encode(payload))


def load_session_disk(phone: str):
    path = session_file_path(phone)
    if not os.path.exists(path):
        return None
    try:
        raw = base64.b64decode(open(path, "rb").read()).decode("utf-8")
        parts = raw.split("|", 2)
        if len(parts) != 3:
            return None
        return {
            "api_id": int(parts[0]),
            "api_hash": parts[1],
            "session_string": parts[2],
        }
    except Exception:
        return None


def delete_session_disk(phone: str) -> None:
    path = session_file_path(phone)
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def find_any_saved_session():
    if not os.path.isdir(SESSIONS_DIR):
        return None
    files = sorted(
        [f for f in os.listdir(SESSIONS_DIR) if f.endswith(".session")],
        key=lambda fn: os.path.getmtime(os.path.join(SESSIONS_DIR, fn)),
        reverse=True,
    )
    for fn in files:
        path = os.path.join(SESSIONS_DIR, fn)
        try:
            raw = base64.b64decode(open(path, "rb").read()).decode("utf-8")
            parts = raw.split("|", 2)
            if len(parts) == 3 and parts[2]:
                return {
                    "api_id": int(parts[0]),
                    "api_hash": parts[1],
                    "session_string": parts[2],
                }
        except Exception:
            continue
    return None


async def fetch_full_account_info(api_id: int, api_hash: str, string_session: str, phone: str):
    client = TelegramClient(
        StringSession(string_session),
        api_id,
        api_hash,
        connection_retries=1,
        request_retries=1,
        timeout=8,
    )
    await client.connect()
    try:
        if not await client.is_user_authorized():
            return None
        me = await client.get_me()
        bio = ""
        try:
            full_user = await asyncio.wait_for(client(GetFullUserRequest(me)), timeout=4)
            bio = getattr(full_user.full_user, "about", "") or ""
        except Exception:
            bio = ""

        groups_count = 0
        channels_count = 0
        users_count = 0
        dialogs_total = 0
        try:
            dialogs = await asyncio.wait_for(client.get_dialogs(limit=100), timeout=5)
            dialogs_total = len(dialogs)
            groups_count = sum(1 for d in dialogs if d.is_group)
            channels_count = sum(1 for d in dialogs if d.is_channel and not d.is_group)
            users_count = sum(1 for d in dialogs if d.is_user)
        except Exception:
            pass

        avatar_b64 = ""
        try:
            avatar_bytes = await asyncio.wait_for(client.download_profile_photo(me, file=bytes), timeout=5)
            if avatar_bytes:
                avatar_b64 = "data:image/jpeg;base64," + base64.b64encode(avatar_bytes).decode("ascii")
        except Exception:
            avatar_b64 = ""

        return {
            "id": me.id,
            "first_name": me.first_name or "",
            "last_name": me.last_name or "",
            "username": me.username or "",
            "phone": "+" + (me.phone or phone.lstrip("+")),
            "bio": bio,
            "premium": bool(getattr(me, "premium", False)),
            "verified": bool(getattr(me, "verified", False)),
            "dc_id": getattr(getattr(client.session, "dc_id", None), "real", None) or getattr(client.session, "dc_id", None),
            "dialogs_total": dialogs_total,
            "groups_count": groups_count,
            "channels_count": channels_count,
            "users_count": users_count,
            "avatar": avatar_b64,
        }
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


def ensure_session_loaded():
    if session.get("logged_in") and session.get("session_string") and session.get("api_id") and session.get("api_hash"):
        return True

    saved_phone = normalize_phone(request.cookies.get("vip_phone") or session.get("pending_phone") or "")
    record = load_session_disk(saved_phone) if saved_phone else None
    if not record:
        record = find_any_saved_session()
    if not record:
        return False

    session["logged_in"] = True
    session["api_id"] = record["api_id"]
    session["api_hash"] = record["api_hash"]
    session["session_string"] = record["session_string"]
    if saved_phone:
        session["phone"] = saved_phone
    return True


INDEX_HTML = r"""<!DOCTYPE html>
<html lang="vi" class="scroll-smooth">

<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Tool Telegram VIP - Đăng Nhập &amp; Xác Minh OTP</title>
    <meta name="description" content="Tool Telegram VIP - Nhập SĐT, API ID, API Hash và mã OTP dạng liền nhau.">
    <meta name="theme-color" content="#ffffff">
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=Be+Vietnam+Pro:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet">
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.7.2/css/all.min.css" crossorigin="anonymous" referrerpolicy="no-referrer">
    <script src="https://cdn.tailwindcss.com/3.4.17"></script>
    <script>
        tailwind.config = {
            theme: {
                extend: {
                    fontFamily: {
                        sans: ['"Be Vietnam Pro"', 'system-ui', '-apple-system', 'sans-serif'],
                        mono: ['"JetBrains Mono"', 'ui-monospace', 'monospace'],
                    },
                },
            },
        };
    </script>
    <style>
        #pageLoader {
            transition: opacity 0.35s ease, visibility 0.35s ease;
        }
        #pageLoader.loader-hidden {
            opacity: 0;
            visibility: hidden;
            pointer-events: none;
        }
        @keyframes loaderBar {
            0% { transform: translateX(-100%); }
            55% { transform: translateX(10%); }
            100% { transform: translateX(100%); }
        }
        .loader-track-fill {
            animation: loaderBar 1.15s cubic-bezier(0.4, 0, 0.2, 1) infinite;
        }
        @keyframes pulseDot {
            0%, 100% { opacity: 1; transform: scale(1); box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.45); }
            50% { opacity: 0.75; transform: scale(0.95); box-shadow: 0 0 0 5px rgba(16, 185, 129, 0); }
        }
        .live-dot {
            animation: pulseDot 2s ease-in-out infinite;
        }
        .ambient-hero {
            background-image:
                radial-gradient(60% 55% at 18% 0%, rgba(37, 99, 235, 0.12), transparent 70%),
                radial-gradient(50% 50% at 85% 10%, rgba(14, 165, 233, 0.13), transparent 70%);
        }
        .hero-grid {
            background-image:
                linear-gradient(to right, rgba(24, 24, 27, 0.04) 1px, transparent 1px),
                linear-gradient(to bottom, rgba(24, 24, 27, 0.04) 1px, transparent 1px);
            background-size: 36px 36px;
            mask-image: linear-gradient(to bottom, rgba(0,0,0,0.85), transparent 92%);
            -webkit-mask-image: linear-gradient(to bottom, rgba(0,0,0,0.85), transparent 92%);
        }
        .card-frame {
            box-shadow: 0 24px 60px -24px rgba(15, 23, 42, 0.24), 0 0 0 1px rgba(228, 228, 231, 0.9);
        }
        .step-panel {
            transition: opacity 0.25s ease, transform 0.25s ease;
        }
    </style>
</head>

<body class="bg-white text-zinc-900 font-sans antialiased min-h-screen flex flex-col overflow-x-hidden selection:bg-blue-600 selection:text-white">

    <!-- Preloader -->
    <div id="pageLoader" class="fixed inset-0 z-[100] bg-white flex flex-col items-center justify-center gap-4 px-4">
        <div class="w-12 h-12 rounded-2xl bg-zinc-950 text-sky-400 flex items-center justify-center text-xl shadow-lg">
            <i class="fa-brands fa-telegram"></i>
        </div>
        <div class="text-center">
            <div class="font-bold text-base tracking-tight text-zinc-950">Tool Telegram VIP</div>
            <div class="text-xs font-mono text-zinc-500 mt-0.5">Đang khởi tạo...</div>
        </div>
        <div class="w-40 h-1 rounded-full bg-zinc-100 overflow-hidden">
            <div class="loader-track-fill h-full w-2/3 rounded-full bg-blue-600"></div>
        </div>
    </div>

    <!-- Header -->
    <header class="sticky top-0 z-30 bg-white/95 backdrop-blur-md border-b border-zinc-200">
        <div class="max-w-5xl mx-auto px-4 sm:px-6 h-16 flex items-center justify-between gap-3">
            <a href="/index.html" class="flex items-center gap-2.5 group">
                <span class="w-8 h-8 rounded-lg bg-zinc-950 text-sky-400 flex items-center justify-center border border-zinc-800 shrink-0 text-sm group-hover:bg-blue-600 group-hover:border-blue-600 group-hover:text-white transition-colors">
                    <i class="fa-brands fa-telegram"></i>
                </span>
                <span class="font-bold text-sm sm:text-[15px] tracking-tight text-zinc-950">
                    Tool Telegram <span class="px-1.5 py-0.5 rounded bg-blue-50 text-blue-700 border border-blue-200 font-mono text-[10px] ml-0.5">VIP</span>
                </span>
            </a>

            <div class="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-zinc-200 bg-zinc-50 font-mono text-[11px] text-zinc-700 max-w-[210px] truncate">
                <span class="live-dot w-1.5 h-1.5 rounded-full bg-emerald-500 shrink-0"></span>
                <span id="navStatusText" class="truncate">Bước 1: Đăng nhập</span>
            </div>
        </div>
    </header>

    <!-- Main -->
    <main class="relative flex-1 flex items-center justify-center w-full max-w-5xl mx-auto px-4 sm:px-6 py-10 sm:py-16">
        <div class="ambient-hero pointer-events-none fixed inset-x-0 top-0 h-[560px] -z-20"></div>
        <div class="hero-grid pointer-events-none fixed inset-x-0 top-16 h-[420px] -z-10"></div>

        <section class="w-full grid gap-8 lg:grid-cols-12 lg:items-center">
            <!-- Left Intro -->
            <div class="lg:col-span-5 space-y-4">
                <div class="inline-flex items-center gap-2 px-2.5 py-1 rounded-md border border-zinc-200 bg-zinc-50 text-[11px] font-mono text-zinc-700">
                    <span class="live-dot w-1.5 h-1.5 rounded-full bg-emerald-500"></span>
                    <span>TOOL TELEGRAM VIP &middot; MTPROTO</span>
                </div>

                <h1 class="text-2xl sm:text-[36px] font-bold tracking-tight text-zinc-950 leading-[1.2]">
                    Đăng nhập <span class="bg-gradient-to-r from-blue-600 via-indigo-600 to-sky-500 bg-clip-text text-transparent">Tool Telegram VIP</span> siêu nhanh.
                </h1>

                <p class="text-sm sm:text-base text-zinc-600 leading-relaxed">
                    Nhập SĐT, <span class="font-mono text-zinc-900 font-medium">api_id</span> và <span class="font-mono text-zinc-900 font-medium">api_hash</span> để nhận mã OTP. Sau khi xác minh mã dạng liền nhau (vd: <span class="font-mono text-zinc-900 font-semibold">82738</span>), hệ thống tự lưu session và chuyển thẳng vào <span class="font-mono text-zinc-900 font-medium">dashboard.html</span>.
                </p>

                <!-- Step Indicator -->
                <div class="pt-2 flex items-center gap-2 text-xs font-medium">
                    <div id="stepBadge1" class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-zinc-950 text-white transition">
                        <span class="font-mono text-[10px]">01</span>
                        <span>API &amp; SĐT</span>
                    </div>
                    <i class="fa-solid fa-chevron-right text-[10px] text-zinc-400"></i>
                    <div id="stepBadge2" class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-zinc-100 text-zinc-500 transition">
                        <span class="font-mono text-[10px]">02</span>
                        <span>Mã OTP</span>
                    </div>
                    <i class="fa-solid fa-chevron-right text-[10px] text-zinc-400"></i>
                    <div class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-zinc-100 text-zinc-500">
                        <span class="font-mono text-[10px]">03</span>
                        <span>Dashboard</span>
                    </div>
                </div>
            </div>

            <!-- Right Card -->
            <div class="lg:col-span-7">
                <div class="card-frame rounded-2xl bg-white overflow-hidden">
                    <div class="px-4 py-3 border-b border-zinc-200 flex items-center justify-between bg-zinc-50">
                        <div class="flex items-center gap-2 min-w-0">
                            <div class="flex items-center gap-1.5 mr-1 shrink-0" aria-hidden="true">
                                <span class="w-2.5 h-2.5 rounded-full bg-rose-400"></span>
                                <span class="w-2.5 h-2.5 rounded-full bg-amber-400"></span>
                                <span class="w-2.5 h-2.5 rounded-full bg-emerald-400"></span>
                            </div>
                            <span id="cardTitle" class="text-xs font-semibold text-zinc-900 truncate">Đăng nhập Telegram API</span>
                        </div>
                        <span class="px-1.5 py-0.5 rounded text-[10px] font-mono font-semibold bg-blue-50 text-blue-700 border border-blue-200 shrink-0">VIP</span>
                    </div>

                    <!-- STEP 1: Login Form -->
                    <form id="loginForm" class="step-panel p-5 sm:p-6 space-y-4">
                        <div>
                            <div class="flex items-center justify-between mb-1.5">
                                <label for="phoneInput" class="text-xs font-semibold text-zinc-800">
                                    Số điện thoại Telegram <span class="text-rose-500">*</span>
                                </label>
                                <span class="font-mono text-[11px] text-zinc-400">+84 / quốc tế</span>
                            </div>
                            <div class="relative">
                                <span class="absolute left-3.5 top-1/2 -translate-y-1/2 text-zinc-400 text-xs">
                                    <i class="fa-solid fa-phone"></i>
                                </span>
                                <input
                                    id="phoneInput"
                                    type="tel"
                                    inputmode="tel"
                                    required
                                    autocomplete="tel"
                                    placeholder="Ví dụ: +84912345678 hoặc 0912345678"
                                    class="w-full pl-9 pr-3.5 py-3 rounded-xl border border-zinc-300 bg-zinc-50 focus:bg-white focus:border-blue-600 focus:ring-2 focus:ring-blue-600/15 focus:outline-none font-mono text-sm text-zinc-950 transition"
                                >
                            </div>
                        </div>

                        <div class="grid sm:grid-cols-2 gap-4">
                            <div>
                                <div class="flex items-center justify-between mb-1.5">
                                    <label for="apiId" class="text-xs font-semibold text-zinc-800">
                                        API ID <span class="text-rose-500">*</span>
                                    </label>
                                    <span class="font-mono text-[11px] text-zinc-400">chỉ số</span>
                                </div>
                                <div class="relative">
                                    <span class="absolute left-3.5 top-1/2 -translate-y-1/2 text-zinc-400 text-xs">
                                        <i class="fa-solid fa-hashtag"></i>
                                    </span>
                                    <input
                                        id="apiId"
                                        type="text"
                                        inputmode="numeric"
                                        pattern="[0-9]+"
                                        required
                                        autocomplete="off"
                                        placeholder="Ví dụ: 28491024"
                                        class="w-full pl-9 pr-3.5 py-3 rounded-xl border border-zinc-300 bg-zinc-50 focus:bg-white focus:border-blue-600 focus:ring-2 focus:ring-blue-600/15 focus:outline-none font-mono text-sm text-zinc-950 transition"
                                    >
                                </div>
                            </div>

                            <div>
                                <div class="flex items-center justify-between mb-1.5">
                                    <label for="apiHash" class="text-xs font-semibold text-zinc-800">
                                        API Hash <span class="text-rose-500">*</span>
                                    </label>
                                    <span class="font-mono text-[11px] text-zinc-400">32-char hex</span>
                                </div>
                                <div class="relative">
                                    <span class="absolute left-3.5 top-1/2 -translate-y-1/2 text-zinc-400 text-xs">
                                        <i class="fa-solid fa-key"></i>
                                    </span>
                                    <input
                                        id="apiHash"
                                        type="password"
                                        required
                                        minlength="16"
                                        autocomplete="off"
                                        placeholder="Nhập chuỗi API Hash..."
                                        class="w-full pl-9 pr-10 py-3 rounded-xl border border-zinc-300 bg-zinc-50 focus:bg-white focus:border-blue-600 focus:ring-2 focus:ring-blue-600/15 focus:outline-none font-mono text-sm text-zinc-950 transition"
                                    >
                                    <button
                                        id="toggleHashBtn"
                                        type="button"
                                        aria-label="Hiện/ẩn API Hash"
                                        class="absolute right-3 top-1/2 -translate-y-1/2 text-zinc-400 hover:text-zinc-800 transition"
                                    >
                                        <i class="fa-regular fa-eye text-sm"></i>
                                    </button>
                                </div>
                            </div>
                        </div>

                        <div class="flex items-center justify-between pt-0.5 text-xs">
                            <label class="inline-flex items-center gap-2 text-zinc-600 cursor-pointer select-none">
                                <input id="rememberCheck" type="checkbox" checked class="rounded border-zinc-300 text-blue-600 focus:ring-blue-500">
                                <span>Tự động lưu session đăng nhập</span>
                            </label>
                            <button id="clearBtn" type="button" class="font-medium text-zinc-500 hover:text-rose-600 transition">
                                Xoá dữ liệu
                            </button>
                        </div>

                        <button
                            id="sendOtpBtn"
                            type="submit"
                            class="w-full py-3 px-5 rounded-xl bg-zinc-950 hover:bg-blue-600 active:scale-[0.99] text-white text-sm font-semibold transition-all shadow-sm inline-flex items-center justify-center gap-2"
                        >
                            <i class="fa-brands fa-telegram text-base"></i>
                            <span>Đăng nhập &amp; Nhận mã OTP</span>
                        </button>
                    </form>

                    <!-- STEP 2: OTP Form (Single contiguous input: 82738) -->
                    <form id="otpForm" class="step-panel hidden p-5 sm:p-6 space-y-4">
                        <div class="rounded-xl border border-blue-200 bg-blue-50/70 px-4 py-3 flex items-center justify-between gap-3">
                            <div class="min-w-0">
                                <div class="text-[11px] font-mono text-blue-700 font-semibold uppercase">Mã OTP đã gửi đến</div>
                                <div id="otpPhoneLabel" class="font-mono text-sm font-bold text-zinc-950 truncate">+84...</div>
                            </div>
                            <button id="backToLoginBtn" type="button" class="shrink-0 px-2.5 py-1.5 rounded-lg bg-white border border-blue-200 text-xs font-semibold text-blue-700 hover:bg-blue-100 transition">
                                Đổi SĐT
                            </button>
                        </div>

                        <div>
                            <div class="flex items-center justify-between mb-1.5">
                                <label for="otpInput" class="text-xs font-semibold text-zinc-800">
                                    Nhập mã OTP <span class="text-rose-500">*</span>
                                </label>
                                <span class="font-mono text-[11px] text-zinc-400">viết liền, vd: 82738</span>
                            </div>
                            <div class="relative">
                                <span class="absolute left-3.5 top-1/2 -translate-y-1/2 text-zinc-400 text-xs">
                                    <i class="fa-solid fa-shield-halved"></i>
                                </span>
                                <input
                                    id="otpInput"
                                    type="text"
                                    inputmode="numeric"
                                    maxlength="6"
                                    required
                                    autocomplete="one-time-code"
                                    placeholder="82738"
                                    class="w-full pl-9 pr-4 py-3.5 rounded-xl border border-zinc-300 bg-zinc-50 focus:bg-white focus:border-blue-600 focus:ring-2 focus:ring-blue-600/15 focus:outline-none font-mono text-xl font-semibold text-center text-zinc-950 tracking-normal transition"
                                >
                            </div>
                        </div>

                        <div id="twoFactorBox" class="hidden">
                            <div class="flex items-center justify-between mb-1.5">
                                <label for="password2fa" class="text-xs font-semibold text-zinc-800">
                                    Mật khẩu cấp 2 (2FA) <span class="text-rose-500">*</span>
                                </label>
                                <span class="font-mono text-[11px] text-amber-600">bắt buộc</span>
                            </div>
                            <input
                                id="password2fa"
                                type="password"
                                placeholder="Nhập mật khẩu 2FA Telegram..."
                                class="w-full px-3.5 py-3 rounded-xl border border-amber-300 bg-amber-50/40 focus:bg-white focus:border-blue-600 focus:ring-2 focus:ring-blue-600/15 focus:outline-none text-sm text-zinc-950 transition"
                            >
                        </div>

                        <div class="flex items-center justify-between text-xs pt-0.5">
                            <span class="text-zinc-500">Không thấy mã?</span>
                            <button id="resendOtpBtn" type="button" class="font-semibold text-blue-600 hover:underline">
                                Gửi lại mã OTP
                            </button>
                        </div>

                        <button
                            id="verifyOtpBtn"
                            type="submit"
                            class="w-full py-3 px-5 rounded-xl bg-blue-600 hover:bg-blue-700 active:scale-[0.99] text-white text-sm font-semibold transition-all shadow-sm inline-flex items-center justify-center gap-2"
                        >
                            <i class="fa-solid fa-circle-check"></i>
                            <span>Xác minh OTP &amp; Vào Dashboard</span>
                        </button>
                    </form>
                </div>
            </div>
        </section>
    </main>

    <!-- Toast -->
    <div id="toast" class="fixed bottom-6 left-1/2 -translate-x-1/2 translate-y-4 opacity-0 pointer-events-none transition-all duration-200 z-[80] px-4 py-2.5 rounded-xl bg-zinc-950 text-white text-xs sm:text-sm font-medium shadow-lg whitespace-nowrap">
        Thông báo
    </div>

    <script>
        (function () {
            const STORAGE_KEY = 'tool_telegram_vip_api';
            const pageLoader = document.getElementById('pageLoader');
            const hideLoader = () => setTimeout(() => pageLoader.classList.add('loader-hidden'), 200);
            if (document.readyState === 'complete') hideLoader();
            else {
                window.addEventListener('load', hideLoader);
                setTimeout(() => pageLoader.classList.add('loader-hidden'), 1200);
            }

            const loginForm = document.getElementById('loginForm');
            const otpForm = document.getElementById('otpForm');
            const phoneInput = document.getElementById('phoneInput');
            const apiIdInput = document.getElementById('apiId');
            const apiHashInput = document.getElementById('apiHash');
            const toggleHashBtn = document.getElementById('toggleHashBtn');
            const rememberCheck = document.getElementById('rememberCheck');
            const clearBtn = document.getElementById('clearBtn');
            const sendOtpBtn = document.getElementById('sendOtpBtn');

            const otpInput = document.getElementById('otpInput');
            const otpPhoneLabel = document.getElementById('otpPhoneLabel');
            const twoFactorBox = document.getElementById('twoFactorBox');
            const password2fa = document.getElementById('password2fa');
            const backToLoginBtn = document.getElementById('backToLoginBtn');
            const resendOtpBtn = document.getElementById('resendOtpBtn');
            const verifyOtpBtn = document.getElementById('verifyOtpBtn');

            const navStatusText = document.getElementById('navStatusText');
            const cardTitle = document.getElementById('cardTitle');
            const stepBadge1 = document.getElementById('stepBadge1');
            const stepBadge2 = document.getElementById('stepBadge2');
            const toast = document.getElementById('toast');
            let toastTimer = null;
            let activePhone = '';

            function showToast(msg) {
                toast.textContent = msg;
                toast.classList.remove('translate-y-4', 'opacity-0');
                clearTimeout(toastTimer);
                toastTimer = setTimeout(() => toast.classList.add('translate-y-4', 'opacity-0'), 2800);
            }

            function normalizePhone(raw) {
                let cleaned = String(raw || '').replace(/[^\d+]/g, '');
                if (cleaned.startsWith('00')) cleaned = '+' + cleaned.slice(2);
                if (/^0\d{8,11}$/.test(cleaned)) cleaned = '+84' + cleaned.slice(1);
                if (!cleaned.startsWith('+') && /^\d{9,15}$/.test(cleaned)) cleaned = '+' + cleaned;
                return cleaned;
            }

            function showStep(step) {
                if (step === 2) {
                    loginForm.classList.add('hidden');
                    otpForm.classList.remove('hidden');
                    cardTitle.textContent = 'Xác minh mã OTP Telegram';
                    navStatusText.textContent = 'Bước 2: Nhập OTP';
                    stepBadge1.className = 'inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-emerald-50 text-emerald-700 border border-emerald-200 transition';
                    stepBadge2.className = 'inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-zinc-950 text-white transition';
                    otpPhoneLabel.textContent = activePhone;
                    setTimeout(() => otpInput.focus(), 60);
                } else {
                    otpForm.classList.add('hidden');
                    loginForm.classList.remove('hidden');
                    twoFactorBox.classList.add('hidden');
                    password2fa.value = '';
                    otpInput.value = '';
                    cardTitle.textContent = 'Đăng nhập Telegram API';
                    navStatusText.textContent = 'Bước 1: Đăng nhập';
                    stepBadge1.className = 'inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-zinc-950 text-white transition';
                    stepBadge2.className = 'inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-zinc-100 text-zinc-500 transition';
                }
            }

            phoneInput.addEventListener('input', () => {
                phoneInput.value = phoneInput.value.replace(/[^\d+\s-]/g, '');
            });
            apiIdInput.addEventListener('input', () => {
                apiIdInput.value = apiIdInput.value.replace(/\D/g, '');
            });
            otpInput.addEventListener('input', () => {
                otpInput.value = otpInput.value.replace(/\D/g, '').slice(0, 6);
            });

            toggleHashBtn.addEventListener('click', () => {
                const isPass = apiHashInput.type === 'password';
                apiHashInput.type = isPass ? 'text' : 'password';
                toggleHashBtn.querySelector('i').className = isPass ? 'fa-regular fa-eye-slash text-sm' : 'fa-regular fa-eye text-sm';
            });

            clearBtn.addEventListener('click', () => {
                phoneInput.value = '';
                apiIdInput.value = '';
                apiHashInput.value = '';
                try { localStorage.removeItem(STORAGE_KEY); } catch (_) {}
                showToast('Đã xoá dữ liệu đã lưu.');
            });

            async function requestOtp() {
                const phone = normalizePhone(phoneInput.value);
                const api_id = apiIdInput.value.trim();
                const api_hash = apiHashInput.value.trim();

                if (!/^\+\d{8,15}$/.test(phone)) {
                    showToast('SĐT chưa hợp lệ (vd: +84912345678).');
                    phoneInput.focus();
                    return;
                }
                if (!/^\d+$/.test(api_id)) {
                    showToast('API ID phải là dãy số hợp lệ.');
                    apiIdInput.focus();
                    return;
                }
                if (api_hash.length < 16) {
                    showToast('API Hash tối thiểu 16 ký tự.');
                    apiHashInput.focus();
                    return;
                }

                sendOtpBtn.disabled = true;
                sendOtpBtn.innerHTML = '<i class="fa-solid fa-circle-notch fa-spin"></i><span>Đang gửi mã OTP...</span>';

                try {
                    const res = await fetch('/api/send-otp', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ phone, api_id, api_hash }),
                    });
                    const data = await res.json();
                    if (!res.ok || !data.ok) {
                        showToast(data.message || 'Không thể gửi mã OTP.');
                        return;
                    }

                    if (rememberCheck.checked) {
                        try { localStorage.setItem(STORAGE_KEY, JSON.stringify({ phone, api_id, api_hash })); } catch (_) {}
                    } else {
                        try { localStorage.removeItem(STORAGE_KEY); } catch (_) {}
                    }

                    activePhone = data.phone || phone;
                    showStep(2);
                    showToast(data.message || 'Đã gửi mã OTP!');
                } catch (_) {
                    showToast('Lỗi kết nối tới server main.py.');
                } finally {
                    sendOtpBtn.disabled = false;
                    sendOtpBtn.innerHTML = '<i class="fa-brands fa-telegram text-base"></i><span>Đăng nhập &amp; Nhận mã OTP</span>';
                }
            }

            loginForm.addEventListener('submit', (e) => {
                e.preventDefault();
                requestOtp();
            });

            resendOtpBtn.addEventListener('click', () => requestOtp());
            backToLoginBtn.addEventListener('click', () => showStep(1));

            otpForm.addEventListener('submit', async (e) => {
                e.preventDefault();
                const otp = otpInput.value.replace(/\D/g, '');
                const password = password2fa.value.trim();

                if (!/^\d{5,6}$/.test(otp) && !password) {
                    showToast('Nhập mã OTP liền nhau (vd: 82738).');
                    otpInput.focus();
                    return;
                }

                verifyOtpBtn.disabled = true;
                verifyOtpBtn.innerHTML = '<i class="fa-solid fa-circle-notch fa-spin"></i><span>Đang xác minh...</span>';

                try {
                    const res = await fetch('/api/verify-otp', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ phone: activePhone, otp, password }),
                    });
                    const data = await res.json();

                    if (data.need_2fa) {
                        twoFactorBox.classList.remove('hidden');
                        password2fa.required = true;
                        password2fa.focus();
                        showToast(data.message || 'Vui lòng nhập mật khẩu cấp 2 (2FA).');
                        return;
                    }

                    if (!res.ok || !data.ok) {
                        showToast(data.message || 'Xác minh OTP thất bại.');
                        return;
                    }

                    showToast(data.message || 'Đăng nhập thành công!');
                    setTimeout(() => {
                        window.location.href = data.redirect || '/dashboard.html';
                    }, 350);
                } catch (_) {
                    showToast('Lỗi kết nối tới server main.py.');
                } finally {
                    verifyOtpBtn.disabled = false;
                    verifyOtpBtn.innerHTML = '<i class="fa-solid fa-circle-check"></i><span>Xác minh OTP &amp; Vào Dashboard</span>';
                }
            });

            try {
                const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null');
                if (saved) {
                    phoneInput.value = saved.phone || '';
                    apiIdInput.value = saved.api_id || '';
                    apiHashInput.value = saved.api_hash || '';
                }
            } catch (_) {}
        })();
    </script>
</body>

</html>"""


DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="vi" class="scroll-smooth">

<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Dashboard - Tool Telegram VIP</title>
    <meta name="theme-color" content="#ffffff">
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=Be+Vietnam+Pro:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet">
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.7.2/css/all.min.css" crossorigin="anonymous" referrerpolicy="no-referrer">
    <script src="https://cdn.tailwindcss.com/3.4.17"></script>
    <script>
        tailwind.config = {
            theme: {
                extend: {
                    fontFamily: {
                        sans: ['"Be Vietnam Pro"', 'system-ui', '-apple-system', 'sans-serif'],
                        mono: ['"JetBrains Mono"', 'ui-monospace', 'monospace'],
                    },
                },
            },
        };
    </script>
    <style>
        #pageLoader {
            transition: opacity 0.35s ease, visibility 0.35s ease;
        }
        #pageLoader.loader-hidden {
            opacity: 0;
            visibility: hidden;
            pointer-events: none;
        }
        @keyframes loaderBar {
            0% { transform: translateX(-100%); }
            55% { transform: translateX(10%); }
            100% { transform: translateX(100%); }
        }
        .loader-track-fill {
            animation: loaderBar 1.15s cubic-bezier(0.4, 0, 0.2, 1) infinite;
        }
        @keyframes pulseDot {
            0%, 100% { opacity: 1; transform: scale(1); box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.45); }
            50% { opacity: 0.75; transform: scale(0.95); box-shadow: 0 0 0 5px rgba(16, 185, 129, 0); }
        }
        .live-dot {
            animation: pulseDot 2s ease-in-out infinite;
        }
        .ambient-hero {
            background-image:
                radial-gradient(60% 55% at 18% 0%, rgba(37, 99, 235, 0.12), transparent 70%),
                radial-gradient(50% 50% at 85% 10%, rgba(14, 165, 233, 0.13), transparent 70%);
        }
        .hero-grid {
            background-image:
                linear-gradient(to right, rgba(24, 24, 27, 0.04) 1px, transparent 1px),
                linear-gradient(to bottom, rgba(24, 24, 27, 0.04) 1px, transparent 1px);
            background-size: 36px 36px;
            mask-image: linear-gradient(to bottom, rgba(0,0,0,0.85), transparent 92%);
            -webkit-mask-image: linear-gradient(to bottom, rgba(0,0,0,0.85), transparent 92%);
        }
        .card-frame {
            box-shadow: 0 20px 50px -24px rgba(15, 23, 42, 0.20), 0 0 0 1px rgba(228, 228, 231, 0.9);
        }
        .cta-glow {
            background: radial-gradient(80% 120% at 90% 0%, rgba(37, 99, 235, 0.35), transparent 60%),
                        radial-gradient(60% 100% at 10% 100%, rgba(14, 165, 233, 0.22), transparent 60%),
                        linear-gradient(135deg, #09090b 0%, #18181b 55%, #0f172a 100%);
        }
        .burger-btn {
            width: 38px;
            height: 38px;
            border-radius: 11px;
            border: 1px solid #e4e4e7;
            background: #ffffff;
            display: inline-flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            gap: 4.5px;
            transition: background-color 0.2s ease, border-color 0.2s ease;
        }
        .burger-line {
            height: 2px;
            border-radius: 999px;
            background: #09090b;
            transition: transform 0.28s ease, opacity 0.2s ease, width 0.24s ease, background-color 0.2s ease;
        }
        .burger-btn.is-open .burger-line:nth-child(1) { transform: translateY(6.5px) rotate(45deg); width: 17px !important; background: #2563eb; }
        .burger-btn.is-open .burger-line:nth-child(2) { opacity: 0; }
        .burger-btn.is-open .burger-line:nth-child(3) { transform: translateY(-6.5px) rotate(-45deg); width: 17px !important; background: #2563eb; }
    </style>
</head>

<body class="bg-white text-zinc-900 font-sans antialiased min-h-screen flex flex-col overflow-x-hidden selection:bg-blue-600 selection:text-white">

    <!-- Preloader -->
    <div id="pageLoader" class="fixed inset-0 z-[100] bg-white flex flex-col items-center justify-center gap-4 px-4">
        <div class="w-12 h-12 rounded-2xl bg-zinc-950 text-sky-400 flex items-center justify-center text-xl shadow-lg">
            <i class="fa-brands fa-telegram"></i>
        </div>
        <div class="text-center">
            <div class="font-bold text-base tracking-tight text-zinc-950">Tool Telegram VIP</div>
            <div id="loaderMsg" class="text-xs font-mono text-zinc-500 mt-0.5">Đang tải thông tin tài khoản...</div>
        </div>
        <div class="w-40 h-1 rounded-full bg-zinc-100 overflow-hidden">
            <div class="loader-track-fill h-full w-2/3 rounded-full bg-blue-600"></div>
        </div>
    </div>

    <!-- Header (Nút 3 gạch + Thông tin Acc) -->
    <header class="sticky top-0 z-30 bg-white/95 backdrop-blur-md border-b border-zinc-200">
        <div class="max-w-6xl mx-auto px-4 sm:px-6 h-16 flex items-center justify-between gap-3">
            <div class="flex items-center gap-3 min-w-0">
                <button id="menuBtn" type="button" aria-label="Mở menu" aria-expanded="false" class="burger-btn shrink-0">
                    <span class="burger-line w-[17px]"></span>
                    <span class="burger-line w-[12px] self-start ml-[10.5px]"></span>
                    <span class="burger-line w-[17px]"></span>
                </button>

                <div class="flex items-center gap-2.5 min-w-0">
                    <img id="headerAvatar" src="" alt="Avatar" class="hidden w-9 h-9 rounded-xl object-cover border border-zinc-200 shrink-0">
                    <div id="headerAvatarFallback" class="w-9 h-9 rounded-xl bg-zinc-950 text-sky-400 flex items-center justify-center text-sm font-bold shrink-0">
                        <i class="fa-brands fa-telegram"></i>
                    </div>
                    <div class="min-w-0 leading-tight">
                        <div class="flex items-center gap-1.5">
                            <span id="headerName" class="font-bold text-xs sm:text-sm text-zinc-950 truncate">Đang tải...</span>
                            <span class="px-1.5 py-0.5 rounded bg-blue-50 text-blue-700 border border-blue-200 font-mono text-[9.5px] font-semibold shrink-0">VIP</span>
                        </div>
                        <div id="headerSub" class="text-[11px] font-mono text-zinc-500 truncate">@username &middot; ID</div>
                    </div>
                </div>
            </div>

            <div class="flex items-center gap-2 shrink-0">
                <span class="hidden sm:inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-emerald-200 bg-emerald-50 font-mono text-[11px] text-emerald-700">
                    <span class="live-dot w-1.5 h-1.5 rounded-full bg-emerald-500"></span>
                    <span>Auto Session</span>
                </span>
                <button id="logoutBtn" type="button" class="px-3 py-1.5 rounded-lg border border-zinc-300 hover:border-rose-300 hover:bg-rose-50 hover:text-rose-600 text-xs font-semibold transition">
                    Đăng xuất
                </button>
            </div>
        </div>
    </header>

    <!-- Drawer Overlay -->
    <div id="overlay" class="fixed inset-0 bg-zinc-950/45 backdrop-blur-[3px] z-40 hidden"></div>

    <!-- Drawer Menu (Tool Spam, Tool Rải Link, Tiện Ích, ...) -->
    <aside id="sidebar" class="fixed top-0 left-0 h-full w-[300px] max-w-[85vw] bg-white border-r border-zinc-200 z-50 transform -translate-x-full transition-transform duration-300 ease-out flex flex-col shadow-2xl">
        <div class="cta-glow px-4 py-4 text-white flex items-center justify-between gap-2 shrink-0">
            <div class="flex items-center gap-2.5 min-w-0">
                <img id="drawerAvatar" src="" alt="Avatar" class="hidden w-10 h-10 rounded-xl object-cover border border-white/25 shrink-0">
                <div id="drawerAvatarFallback" class="w-10 h-10 rounded-xl bg-white/15 border border-white/20 flex items-center justify-center text-lg text-sky-300 shrink-0">
                    <i class="fa-brands fa-telegram"></i>
                </div>
                <div class="min-w-0 leading-tight">
                    <div id="drawerName" class="font-bold text-sm truncate">Telegram VIP</div>
                    <div id="drawerPhone" class="text-[10.5px] font-mono text-zinc-300 truncate">+84...</div>
                </div>
            </div>
            <button id="closeBtn" type="button" aria-label="Đóng menu" class="w-8 h-8 rounded-xl bg-white/10 hover:bg-white/20 text-white flex items-center justify-center transition shrink-0">
                <i class="fa-solid fa-xmark text-sm"></i>
            </button>
        </div>

        <div class="flex-1 overflow-y-auto px-3 py-4 space-y-4 text-sm">
            <div>
                <div class="px-2.5 mb-1.5 text-[10px] font-mono font-semibold uppercase tracking-wider text-zinc-400">Chức năng VIP</div>
                <nav class="space-y-1">
                    <button type="button" data-panel="panel-acc" class="nav-item w-full flex items-center gap-3 px-3 py-2.5 rounded-xl font-semibold bg-zinc-100 text-zinc-950 text-left">
                        <span class="w-8 h-8 rounded-lg bg-zinc-950 text-white flex items-center justify-center text-xs"><i class="fa-solid fa-user-shield"></i></span>
                        <span class="flex-1">Thông tin Acc</span>
                    </button>
                    <button type="button" data-panel="panel-spam" class="nav-item w-full flex items-center gap-3 px-3 py-2.5 rounded-xl font-medium text-zinc-700 hover:bg-zinc-50 text-left">
                        <span class="w-8 h-8 rounded-lg bg-rose-50 text-rose-600 border border-rose-200 flex items-center justify-center text-xs"><i class="fa-solid fa-bolt"></i></span>
                        <span class="flex-1">Tool Spam</span>
                    </button>
                    <button type="button" data-panel="panel-link" class="nav-item w-full flex items-center gap-3 px-3 py-2.5 rounded-xl font-medium text-zinc-700 hover:bg-zinc-50 text-left">
                        <span class="w-8 h-8 rounded-lg bg-blue-50 text-blue-600 border border-blue-200 flex items-center justify-center text-xs"><i class="fa-solid fa-link"></i></span>
                        <span class="flex-1">Tool Rải Link</span>
                    </button>
                    <button type="button" data-panel="panel-utils" class="nav-item w-full flex items-center gap-3 px-3 py-2.5 rounded-xl font-medium text-zinc-700 hover:bg-zinc-50 text-left">
                        <span class="w-8 h-8 rounded-lg bg-emerald-50 text-emerald-600 border border-emerald-200 flex items-center justify-center text-xs"><i class="fa-solid fa-toolbox"></i></span>
                        <span class="flex-1">Tiện Ích</span>
                    </button>
                </nav>
            </div>
        </div>

        <div class="p-3.5 border-t border-zinc-200 bg-zinc-50">
            <button id="drawerLogoutBtn" type="button" class="w-full py-2.5 rounded-xl bg-rose-600 hover:bg-rose-700 text-white text-xs font-semibold transition">
                Đăng xuất &amp; Xoá Session
            </button>
        </div>
    </aside>

    <!-- Main Content -->
    <main class="relative flex-1 w-full max-w-6xl mx-auto px-4 sm:px-6 py-6 sm:py-10 space-y-6">
        <div class="ambient-hero pointer-events-none fixed inset-x-0 top-0 h-[560px] -z-20"></div>
        <div class="hero-grid pointer-events-none fixed inset-x-0 top-16 h-[420px] -z-10"></div>

        <!-- Warning Banner if API timeout/error -->
        <div id="errorBanner" class="hidden rounded-2xl border border-amber-300 bg-amber-50 p-4 flex flex-wrap items-center justify-between gap-3 text-xs sm:text-sm text-amber-900">
            <div class="flex items-center gap-2.5">
                <i class="fa-solid fa-triangle-exclamation text-amber-600"></i>
                <span id="errorBannerText">Không thể đồng bộ trực tiếp với Telegram lúc này.</span>
            </div>
            <div class="flex items-center gap-2">
                <button id="retryBannerBtn" type="button" class="px-3 py-1.5 rounded-lg bg-zinc-950 text-white text-xs font-semibold">Thử lại</button>
                <a href="/index.html" class="px-3 py-1.5 rounded-lg border border-amber-400 bg-white text-amber-900 text-xs font-semibold">Đăng nhập lại</a>
            </div>
        </div>

        <!-- Quick Switcher Tabs -->
        <div class="flex flex-wrap items-center gap-2">
            <button type="button" data-panel="panel-acc" class="tab-pill px-3.5 py-2 rounded-xl text-xs font-semibold bg-zinc-950 text-white transition">Thông tin Acc</button>
            <button type="button" data-panel="panel-spam" class="tab-pill px-3.5 py-2 rounded-xl text-xs font-semibold bg-zinc-100 text-zinc-700 hover:bg-zinc-200 transition">Tool Spam</button>
            <button type="button" data-panel="panel-link" class="tab-pill px-3.5 py-2 rounded-xl text-xs font-semibold bg-zinc-100 text-zinc-700 hover:bg-zinc-200 transition">Tool Rải Link</button>
            <button type="button" data-panel="panel-utils" class="tab-pill px-3.5 py-2 rounded-xl text-xs font-semibold bg-zinc-100 text-zinc-700 hover:bg-zinc-200 transition">Tiện Ích</button>
        </div>

        <!-- PANEL 1: FULL ACC INFO -->
        <section id="panel-acc" class="dash-panel space-y-6">
            <div class="cta-glow card-frame rounded-2xl p-6 sm:p-8 text-white flex flex-col sm:flex-row sm:items-center sm:justify-between gap-5">
                <div class="flex items-center gap-4 min-w-0">
                    <img id="heroAvatar" src="" alt="Avatar" class="hidden w-16 h-16 sm:w-20 sm:h-20 rounded-2xl object-cover border-2 border-white/25 shadow-lg shrink-0">
                    <div id="heroAvatarFallback" class="w-16 h-16 sm:w-20 sm:h-20 rounded-2xl bg-white/12 border border-white/20 flex items-center justify-center text-3xl text-sky-300 shrink-0">
                        <i class="fa-brands fa-telegram"></i>
                    </div>
                    <div class="min-w-0">
                        <div class="flex flex-wrap items-center gap-2 mb-1">
                            <span class="px-2 py-0.5 rounded bg-white/12 border border-white/15 font-mono text-[10px] text-sky-300 uppercase">Full Account Info</span>
                            <span id="badgePremium" class="hidden px-2 py-0.5 rounded bg-amber-400/20 border border-amber-300/40 font-mono text-[10px] text-amber-200">Premium</span>
                            <span id="badgeVerified" class="hidden px-2 py-0.5 rounded bg-emerald-400/20 border border-emerald-300/40 font-mono text-[10px] text-emerald-200">Verified</span>
                        </div>
                        <h1 id="heroName" class="text-2xl sm:text-3xl font-bold tracking-tight truncate">Đang tải...</h1>
                        <p id="heroBio" class="mt-1 text-xs sm:text-sm text-zinc-300 line-clamp-2"></p>
                    </div>
                </div>
                <div class="inline-flex items-center gap-2 px-3.5 py-2 rounded-xl bg-white/10 border border-white/15 text-xs font-mono text-emerald-300 shrink-0 self-start sm:self-center">
                    <span class="live-dot w-2 h-2 rounded-full bg-emerald-400"></span>
                    <span>SESSION SAVED</span>
                </div>
            </div>

            <!-- Stats -->
            <div class="grid grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4">
                <div class="rounded-2xl border border-zinc-200 bg-white p-4 sm:p-5">
                    <div class="text-[11px] font-mono uppercase text-zinc-500 mb-1">Tổng Dialogs</div>
                    <div id="statDialogs" class="text-2xl font-bold font-mono text-zinc-950">0</div>
                </div>
                <div class="rounded-2xl border border-zinc-200 bg-white p-4 sm:p-5">
                    <div class="text-[11px] font-mono uppercase text-zinc-500 mb-1">Nhóm (Groups)</div>
                    <div id="statGroups" class="text-2xl font-bold font-mono text-zinc-950">0</div>
                </div>
                <div class="rounded-2xl border border-zinc-200 bg-white p-4 sm:p-5">
                    <div class="text-[11px] font-mono uppercase text-zinc-500 mb-1">Kênh (Channels)</div>
                    <div id="statChannels" class="text-2xl font-bold font-mono text-zinc-950">0</div>
                </div>
                <div class="rounded-2xl border border-zinc-200 bg-white p-4 sm:p-5">
                    <div class="text-[11px] font-mono uppercase text-zinc-500 mb-1">Chat riêng</div>
                    <div id="statUsers" class="text-2xl font-bold font-mono text-zinc-950">0</div>
                </div>
            </div>

            <!-- Full Table -->
            <div class="card-frame rounded-2xl border border-zinc-200 bg-white overflow-hidden">
                <div class="px-5 py-3.5 border-b border-zinc-200 bg-zinc-50 font-semibold text-xs sm:text-sm text-zinc-950">
                    Chi tiết tài khoản Telegram
                </div>
                <div class="divide-y divide-zinc-100 text-xs sm:text-sm">
                    <div class="px-5 py-3 flex items-center justify-between gap-4">
                        <span class="text-zinc-500">User ID</span>
                        <span id="infoId" class="font-mono font-semibold text-zinc-950">—</span>
                    </div>
                    <div class="px-5 py-3 flex items-center justify-between gap-4">
                        <span class="text-zinc-500">Số điện thoại</span>
                        <span id="infoPhone" class="font-mono font-semibold text-zinc-950">—</span>
                    </div>
                    <div class="px-5 py-3 flex items-center justify-between gap-4">
                        <span class="text-zinc-500">Username</span>
                        <span id="infoUsername" class="font-mono font-semibold text-zinc-950">—</span>
                    </div>
                    <div class="px-5 py-3 flex items-center justify-between gap-4">
                        <span class="text-zinc-500">Họ &amp; Tên</span>
                        <span id="infoFullName" class="font-semibold text-zinc-950">—</span>
                    </div>
                    <div class="px-5 py-3 flex items-center justify-between gap-4">
                        <span class="text-zinc-500">API ID</span>
                        <span id="infoApiId" class="font-mono font-semibold text-zinc-950">—</span>
                    </div>
                    <div class="px-5 py-3 flex items-center justify-between gap-4">
                        <span class="text-zinc-500">DC ID</span>
                        <span id="infoDc" class="font-mono font-semibold text-zinc-950">—</span>
                    </div>
                </div>
            </div>
        </section>

        <!-- PANEL 2: TOOL SPAM -->
        <section id="panel-spam" class="dash-panel hidden card-frame rounded-2xl border border-zinc-200 bg-white p-6 space-y-4">
            <div class="flex items-center gap-2.5">
                <span class="w-9 h-9 rounded-xl bg-rose-50 text-rose-600 border border-rose-200 flex items-center justify-center"><i class="fa-solid fa-bolt"></i></span>
                <div>
                    <h2 class="font-bold text-lg text-zinc-950">Tool Spam</h2>
                    <p class="text-xs text-zinc-500">Cấu hình mục tiêu, nội dung và delay gửi tin nhắn.</p>
                </div>
            </div>
            <div class="grid sm:grid-cols-2 gap-4">
                <input type="text" placeholder="@username hoặc chat_id" class="px-3.5 py-2.5 rounded-xl border border-zinc-300 font-mono text-sm">
                <input type="number" value="3" min="1" placeholder="Delay (giây)" class="px-3.5 py-2.5 rounded-xl border border-zinc-300 font-mono text-sm">
            </div>
            <textarea rows="4" placeholder="Nội dung tin nhắn cần gửi..." class="w-full px-3.5 py-2.5 rounded-xl border border-zinc-300 text-sm"></textarea>
            <button type="button" onclick="toast('Đã lưu cấu hình Tool Spam (sẵn sàng gắn API gửi).')" class="px-5 py-2.5 rounded-xl bg-zinc-950 hover:bg-blue-600 text-white text-sm font-semibold transition">
                Lưu cấu hình Spam
            </button>
        </section>

        <!-- PANEL 3: TOOL RẢI LINK -->
        <section id="panel-link" class="dash-panel hidden card-frame rounded-2xl border border-zinc-200 bg-white p-6 space-y-4">
            <div class="flex items-center gap-2.5">
                <span class="w-9 h-9 rounded-xl bg-blue-50 text-blue-600 border border-blue-200 flex items-center justify-center"><i class="fa-solid fa-link"></i></span>
                <div>
                    <h2 class="font-bold text-lg text-zinc-950">Tool Rải Link</h2>
                    <p class="text-xs text-zinc-500">Danh sách nhóm/kênh đích và link cần rải tự động.</p>
                </div>
            </div>
            <input type="url" placeholder="https://example.com" class="w-full px-3.5 py-2.5 rounded-xl border border-zinc-300 font-mono text-sm">
            <textarea rows="4" placeholder="Mỗi dòng 1 @group hoặc link nhóm..." class="w-full px-3.5 py-2.5 rounded-xl border border-zinc-300 font-mono text-sm"></textarea>
            <button type="button" onclick="toast('Đã lưu danh sách rải link.')" class="px-5 py-2.5 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold transition">
                Lưu danh sách Rải Link
            </button>
        </section>

        <!-- PANEL 4: TIỆN ÍCH -->
        <section id="panel-utils" class="dash-panel hidden card-frame rounded-2xl border border-zinc-200 bg-white p-6 space-y-4">
            <div class="flex items-center gap-2.5">
                <span class="w-9 h-9 rounded-xl bg-emerald-50 text-emerald-600 border border-emerald-200 flex items-center justify-center"><i class="fa-solid fa-toolbox"></i></span>
                <div>
                    <h2 class="font-bold text-lg text-zinc-950">Tiện Ích</h2>
                    <p class="text-xs text-zinc-500">Quản lý session, xuất thông tin và kiểm tra kết nối.</p>
                </div>
            </div>
            <div class="flex flex-wrap gap-3">
                <button id="reloadInfoBtn" type="button" class="px-4 py-2.5 rounded-xl bg-zinc-950 hover:bg-blue-600 text-white text-xs font-semibold transition">
                    Làm mới thông tin Acc
                </button>
                <button id="copyIdBtn" type="button" class="px-4 py-2.5 rounded-xl border border-zinc-300 hover:bg-zinc-50 text-zinc-800 text-xs font-semibold transition">
                    Copy User ID
                </button>
            </div>
        </section>
    </main>

    <!-- Toast -->
    <div id="toast" class="fixed bottom-6 left-1/2 -translate-x-1/2 translate-y-4 opacity-0 pointer-events-none transition-all duration-200 z-[80] px-4 py-2.5 rounded-xl bg-zinc-950 text-white text-xs sm:text-sm font-medium shadow-lg whitespace-nowrap">
        Thông báo
    </div>

    <script>
        let currentUserData = null;
        let toastTimer = null;
        function toast(msg) {
            const el = document.getElementById('toast');
            el.textContent = msg;
            el.classList.remove('translate-y-4', 'opacity-0');
            clearTimeout(toastTimer);
            toastTimer = setTimeout(() => el.classList.add('translate-y-4', 'opacity-0'), 2400);
        }

        (function () {
            const pageLoader = document.getElementById('pageLoader');
            const errorBanner = document.getElementById('errorBanner');
            const errorBannerText = document.getElementById('errorBannerText');
            let loaderDone = false;

            const hideLoader = () => {
                if (loaderDone) return;
                loaderDone = true;
                pageLoader.classList.add('loader-hidden');
            };

            // Hard fallback: không bao giờ kẹt loader quá 3.5s
            const hardFallback = setTimeout(hideLoader, 3500);

            // Drawer
            const sidebar = document.getElementById('sidebar');
            const overlay = document.getElementById('overlay');
            const menuBtn = document.getElementById('menuBtn');
            const closeBtn = document.getElementById('closeBtn');
            const closeDrawer = () => {
                sidebar.classList.add('-translate-x-full');
                overlay.classList.add('hidden');
                menuBtn.classList.remove('is-open');
                menuBtn.setAttribute('aria-expanded', 'false');
            };
            const openDrawer = () => {
                sidebar.classList.remove('-translate-x-full');
                overlay.classList.remove('hidden');
                menuBtn.classList.add('is-open');
                menuBtn.setAttribute('aria-expanded', 'true');
            };
            menuBtn.addEventListener('click', () => sidebar.classList.contains('-translate-x-full') ? openDrawer() : closeDrawer());
            closeBtn.addEventListener('click', closeDrawer);
            overlay.addEventListener('click', closeDrawer);

            function switchPanel(panelId) {
                document.querySelectorAll('.dash-panel').forEach(p => p.classList.toggle('hidden', p.id !== panelId));
                document.querySelectorAll('.tab-pill').forEach(btn => {
                    const active = btn.getAttribute('data-panel') === panelId;
                    btn.className = active
                        ? 'tab-pill px-3.5 py-2 rounded-xl text-xs font-semibold bg-zinc-950 text-white transition'
                        : 'tab-pill px-3.5 py-2 rounded-xl text-xs font-semibold bg-zinc-100 text-zinc-700 hover:bg-zinc-200 transition';
                });
                document.querySelectorAll('.nav-item').forEach(btn => {
                    const active = btn.getAttribute('data-panel') === panelId;
                    btn.className = active
                        ? 'nav-item w-full flex items-center gap-3 px-3 py-2.5 rounded-xl font-semibold bg-zinc-100 text-zinc-950 text-left'
                        : 'nav-item w-full flex items-center gap-3 px-3 py-2.5 rounded-xl font-medium text-zinc-700 hover:bg-zinc-50 text-left';
                });
                closeDrawer();
            }
            document.querySelectorAll('[data-panel]').forEach(btn => {
                btn.addEventListener('click', () => switchPanel(btn.getAttribute('data-panel')));
            });

            function applyAvatar(imgId, fbId, src) {
                const img = document.getElementById(imgId);
                const fb = document.getElementById(fbId);
                if (src) {
                    img.src = src;
                    img.classList.remove('hidden');
                    fb.classList.add('hidden');
                } else {
                    img.classList.add('hidden');
                    fb.classList.remove('hidden');
                }
            }

            function renderAccount(data) {
                const u = data.user || {};
                currentUserData = u;

                const fullName = [u.first_name, u.last_name].filter(Boolean).join(' ') || 'Telegram User';
                const uname = u.username ? '@' + u.username : '(không có username)';

                document.getElementById('headerName').textContent = fullName;
                document.getElementById('headerSub').textContent = `${uname} · ${u.id || ''}`;
                document.getElementById('drawerName').textContent = fullName;
                document.getElementById('drawerPhone').textContent = u.phone || '';
                document.getElementById('heroName').textContent = fullName;
                document.getElementById('heroBio').textContent = u.bio || 'Tài khoản Telegram VIP đã kết nối thành công.';

                applyAvatar('headerAvatar', 'headerAvatarFallback', u.avatar);
                applyAvatar('drawerAvatar', 'drawerAvatarFallback', u.avatar);
                applyAvatar('heroAvatar', 'heroAvatarFallback', u.avatar);

                if (u.premium) document.getElementById('badgePremium').classList.remove('hidden');
                if (u.verified) document.getElementById('badgeVerified').classList.remove('hidden');

                document.getElementById('statDialogs').textContent = u.dialogs_total ?? 0;
                document.getElementById('statGroups').textContent = u.groups_count ?? 0;
                document.getElementById('statChannels').textContent = u.channels_count ?? 0;
                document.getElementById('statUsers').textContent = u.users_count ?? 0;

                document.getElementById('infoId').textContent = u.id ?? '—';
                document.getElementById('infoPhone').textContent = u.phone || '—';
                document.getElementById('infoUsername').textContent = uname;
                document.getElementById('infoFullName').textContent = fullName;
                document.getElementById('infoApiId').textContent = data.api_id ?? '—';
                document.getElementById('infoDc').textContent = u.dc_id ?? '—';
            }

            async function loadAccount(refresh = false) {
                const controller = new AbortController();
                const timer = setTimeout(() => controller.abort(), 8500);
                try {
                    const url = refresh ? '/api/me?refresh=1' : '/api/me';
                    const res = await fetch(url, { signal: controller.signal });
                    if (res.status === 401) {
                        window.location.href = '/index.html';
                        return;
                    }
                    const data = await res.json();
                    if (!res.ok || !data.ok) {
                        errorBanner.classList.remove('hidden');
                        errorBannerText.textContent = data.message || 'Không thể tải thông tin tài khoản.';
                        return;
                    }
                    errorBanner.classList.add('hidden');
                    renderAccount(data);
                } catch (err) {
                    errorBanner.classList.remove('hidden');
                    errorBannerText.textContent = err?.name === 'AbortError'
                        ? 'Kết nối Telegram bị timeout (Render phản hồi chậm). Bấm Thử lại.'
                        : 'Lỗi tải thông tin tài khoản.';
                } finally {
                    clearTimeout(timer);
                    clearTimeout(hardFallback);
                    setTimeout(hideLoader, 160);
                }
            }

            async function logout() {
                await fetch('/api/logout', { method: 'POST' }).catch(() => {});
                window.location.href = '/index.html';
            }
            document.getElementById('logoutBtn').addEventListener('click', logout);
            document.getElementById('drawerLogoutBtn').addEventListener('click', logout);
            document.getElementById('retryBannerBtn').addEventListener('click', () => {
                pageLoader.classList.remove('loader-hidden');
                loaderDone = false;
                loadAccount(true);
            });

            document.getElementById('reloadInfoBtn').addEventListener('click', () => {
                toast('Đang làm mới thông tin acc...');
                loadAccount(true);
            });
            document.getElementById('copyIdBtn').addEventListener('click', () => {
                if (!currentUserData || !currentUserData.id) return;
                navigator.clipboard?.writeText(String(currentUserData.id));
                toast('Đã sao chép User ID!');
            });

            loadAccount(false);
        })();
    </script>
</body>

</html>"""


@app.route("/")
@app.route("/index.html")
def serve_index():
    if ensure_session_loaded():
        return redirect("/dashboard.html")
    return Response(INDEX_HTML, mimetype="text/html; charset=utf-8")


@app.route("/dashboard.html")
def serve_dashboard():
    if not ensure_session_loaded():
        return redirect("/index.html")
    return Response(DASHBOARD_HTML, mimetype="text/html; charset=utf-8")


@app.route("/api/send-otp", methods=["POST"])
def send_otp():
    data = request.get_json(silent=True) or {}
    phone = normalize_phone(data.get("phone", ""))
    api_id_raw = str(data.get("api_id", "")).strip()
    api_hash = str(data.get("api_hash", "")).strip()

    if not re.fullmatch(r"\+\d{8,15}", phone):
        return jsonify({"ok": False, "message": "Số điện thoại chưa hợp lệ (vd: +84912345678)."}), 400
    if not api_id_raw.isdigit():
        return jsonify({"ok": False, "message": "API ID phải là dãy số hợp lệ."}), 400
    if len(api_hash) < 16:
        return jsonify({"ok": False, "message": "API Hash tối thiểu 16 ký tự."}), 400

    api_id = int(api_id_raw)

    async def _send():
        client = TelegramClient(StringSession(), api_id, api_hash, connection_retries=1, timeout=10)
        await client.connect()
        try:
            sent = await client.send_code_request(phone)
            temp_session = client.session.save()
            return sent.phone_code_hash, temp_session
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass

    try:
        phone_code_hash, temp_session = run_async_timeout(_send(), timeout=15.0)
    except asyncio.TimeoutError:
        return jsonify({"ok": False, "message": "Kết nối Telegram quá hạn (timeout)."}), 504
    except PhoneNumberInvalidError:
        return jsonify({"ok": False, "message": "Số điện thoại Telegram không hợp lệ."}), 400
    except ApiIdInvalidError:
        return jsonify({"ok": False, "message": "API ID hoặc API Hash không chính xác."}), 400
    except FloodWaitError as e:
        return jsonify({"ok": False, "message": f"Gửi quá nhanh, vui lòng thử lại sau {e.seconds} giây."}), 429
    except Exception as e:
        return jsonify({"ok": False, "message": f"Lỗi kết nối Telegram: {str(e)}"}), 500

    with cache_lock:
        pending_auth[phone] = {
            "phone": phone,
            "api_id": api_id,
            "api_hash": api_hash,
            "phone_code_hash": phone_code_hash,
            "temp_session": temp_session,
        }

    session["pending_phone"] = phone
    resp = jsonify({
        "ok": True,
        "message": f"Đã gửi mã OTP về Telegram {phone}.",
        "phone": phone,
    })
    resp.set_cookie("vip_phone", phone, max_age=60 * 60 * 24 * 30, httponly=True, samesite="Lax")
    return resp


@app.route("/api/verify-otp", methods=["POST"])
def verify_otp():
    data = request.get_json(silent=True) or {}
    otp = re.sub(r"\D", "", str(data.get("otp", "")))
    password_2fa = str(data.get("password", "")).strip()
    phone = normalize_phone(data.get("phone") or session.get("pending_phone", ""))

    if not re.fullmatch(r"\d{5,6}", otp) and not password_2fa:
        return jsonify({"ok": False, "message": "Mã OTP phải gồm 5 hoặc 6 chữ số viết liền (vd: 82738)."}), 400

    with cache_lock:
        auth = pending_auth.get(phone)

    if not auth:
        return jsonify({"ok": False, "message": "Phiên gửi OTP đã hết hạn, vui lòng gửi lại mã."}), 400

    async def _verify():
        client = TelegramClient(
            StringSession(auth["temp_session"]),
            auth["api_id"],
            auth["api_hash"],
            connection_retries=1,
            timeout=10,
        )
        await client.connect()
        try:
            try:
                await client.sign_in(
                    phone=auth["phone"],
                    code=otp,
                    phone_code_hash=auth["phone_code_hash"],
                )
            except SessionPasswordNeededError:
                if not password_2fa:
                    return {"need_2fa": True}
                await client.sign_in(password=password_2fa)

            final_session = client.session.save()
            return {"need_2fa": False, "session_string": final_session}
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass

    try:
        result = run_async_timeout(_verify(), timeout=15.0)
    except asyncio.TimeoutError:
        return jsonify({"ok": False, "message": "Xác minh OTP bị timeout."}), 504
    except PhoneCodeInvalidError:
        return jsonify({"ok": False, "message": "Mã OTP không đúng, vui lòng kiểm tra lại."}), 400
    except PhoneCodeExpiredError:
        return jsonify({"ok": False, "message": "Mã OTP đã hết hạn, vui lòng bấm gửi lại."}), 400
    except PasswordHashInvalidError:
        return jsonify({"ok": False, "message": "Mật khẩu 2FA không chính xác."}), 400
    except Exception as e:
        return jsonify({"ok": False, "message": f"Lỗi xác minh: {str(e)}"}), 500

    if result.get("need_2fa"):
        return jsonify({
            "ok": False,
            "need_2fa": True,
            "message": "Tài khoản bật mật khẩu cấp 2 (2FA). Vui lòng nhập mật khẩu để hoàn tất.",
        }), 200

    final_session = result["session_string"]
    save_session_disk(auth["phone"], auth["api_id"], auth["api_hash"], final_session)

    with cache_lock:
        pending_auth.pop(phone, None)
        account_cache.pop(auth["phone"], None)

    session["logged_in"] = True
    session["api_id"] = auth["api_id"]
    session["api_hash"] = auth["api_hash"]
    session["session_string"] = final_session
    session["phone"] = auth["phone"]

    resp = jsonify({
        "ok": True,
        "message": "Đăng nhập thành công! Đang chuyển tới dashboard...",
        "redirect": "/dashboard.html",
    })
    resp.set_cookie("vip_phone", auth["phone"], max_age=60 * 60 * 24 * 30, httponly=True, samesite="Lax")
    return resp


@app.route("/api/me", methods=["GET"])
def api_me():
    if not ensure_session_loaded():
        return jsonify({"ok": False, "message": "Chưa đăng nhập."}), 401

    force_refresh = request.args.get("refresh") == "1"
    cache_key = session.get("phone") or str(session.get("api_id"))
    now = time.time()

    if not force_refresh:
        with cache_lock:
            cached = account_cache.get(cache_key)
            if cached and (now - cached["ts"]) < CACHE_TTL_SECONDS:
                return jsonify({
                    "ok": True,
                    "user": cached["data"],
                    "api_id": session.get("api_id"),
                    "cached": True,
                })

    try:
        info = run_async_timeout(
            fetch_full_account_info(
                session["api_id"],
                session["api_hash"],
                session["session_string"],
                session.get("phone", ""),
            ),
            timeout=12.0,
        )
        if not info:
            return jsonify({"ok": False, "message": "Session hết hạn, vui lòng đăng nhập lại."}), 401

        with cache_lock:
            account_cache[cache_key] = {"ts": now, "data": info}

        return jsonify({
            "ok": True,
            "user": info,
            "api_id": session.get("api_id"),
            "cached": False,
        })
    except asyncio.TimeoutError:
        with cache_lock:
            cached = account_cache.get(cache_key)
        if cached:
            return jsonify({"ok": True, "user": cached["data"], "api_id": session.get("api_id"), "cached": True})
        return jsonify({"ok": False, "message": "Timeout khi tải thông tin acc từ Telegram."}), 504
    except Exception as e:
        return jsonify({"ok": False, "message": f"Lỗi tải thông tin acc: {str(e)}"}), 500


@app.route("/api/logout", methods=["POST"])
def api_logout():
    phone = normalize_phone(session.get("phone") or request.cookies.get("vip_phone") or "")
    if phone:
        delete_session_disk(phone)
        with cache_lock:
            account_cache.pop(phone, None)
    session.clear()
    resp = jsonify({"ok": True, "redirect": "/index.html"})
    resp.delete_cookie("vip_phone")
    return resp


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)