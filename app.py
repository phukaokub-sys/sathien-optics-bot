import os
import json
import re
import time
import hmac
import hashlib
import secrets
from functools import wraps
from datetime import datetime, timedelta
from dotenv import load_dotenv
from werkzeug.utils import safe_join
from flask import Flask, request, abort, render_template, redirect, url_for, jsonify, send_file, session

from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration,
    ApiClient,
    MessagingApi,
    ReplyMessageRequest,
    PushMessageRequest,
    TextMessage,
    FlexMessage,
    FlexContainer
)
from linebot.v3.messaging import MessagingApiBlob
from linebot.v3.webhooks import (
    MessageEvent,
    TextMessageContent,
    ImageMessageContent,
    FollowEvent
)

import database

# Load environment variables
load_dotenv()

app = Flask(__name__)

# Session signing key: never use a value written in the code (anyone who reads the repo
# could forge an admin login). Prefer FLASK_SECRET_KEY; otherwise derive a stable key from
# the LINE channel secret, which only lives in .env / Render.
_flask_secret = os.getenv("FLASK_SECRET_KEY", "").strip()
if not _flask_secret:
    _line_secret = os.getenv("LINE_CHANNEL_SECRET", "").strip()
    if _line_secret:
        _flask_secret = hashlib.sha256(("sathien-admin-session:" + _line_secret).encode("utf-8")).hexdigest()
    else:
        _flask_secret = secrets.token_hex(32)
        print("[WARN] FLASK_SECRET_KEY not set - admin logins will reset when the server restarts.")
app.secret_key = _flask_secret
app.permanent_session_lifetime = timedelta(days=30)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = bool(os.getenv("RENDER"))  # HTTPS on Render

# Admin password: set ADMIN_PASSWORD in Render. The old default is kept only so the shop
# is never locked out of the dashboard; a warning is printed until it is changed.
_DEFAULT_ADMIN_PASSWORD = "sathien2026"
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", _DEFAULT_ADMIN_PASSWORD).strip()
if ADMIN_PASSWORD == _DEFAULT_ADMIN_PASSWORD:
    print("[WARN] ADMIN_PASSWORD is still the default. Set a new one in Render > Environment.")

# Simple login brute-force protection: 5 wrong passwords from one IP -> locked for 10 minutes.
_LOGIN_MAX_FAILS = 5
_LOGIN_LOCK_SECONDS = 10 * 60
_login_failures = {}  # ip -> [fail_count, first_fail_time]

def _client_ip():
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"

def _safe_next_url(url):
    # Only allow redirects back into this site (blocks "open redirect" tricks)
    if url and url.startswith("/") and not url.startswith("//") and "\\" not in url:
        return url
    return "/admin"

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get("admin_logged_in"):
            return redirect(url_for("admin_login", next=request.url))
        return f(*args, **kwargs)
    return decorated_function

# Initialize database
database.init_db()
database.migrate_v2()
try:
    _purged = database.purge_old_inbox()
    if _purged:
        print(f"[INFO] Removed {_purged} old chat copies that never became orders (privacy).")
except Exception as _e:
    print(f"[WARN] Inbox purge skipped: {_e}")

# LINE free plan has a small monthly push quota, so pushes are opt-in:
# - ADMIN_LINE_ALERTS=on  -> push new-order/slip alerts to admins (default OFF)
# - FORM_CONFIRM_PUSH=on  -> push a confirmation after web forms (default OFF)
# Replies (when a customer taps a menu button) are always free and unaffected.
ADMIN_LINE_ALERTS = os.getenv("ADMIN_LINE_ALERTS", "off").strip().lower() == "on"
FORM_CONFIRM_PUSH = os.getenv("FORM_CONFIRM_PUSH", "off").strip().lower() == "on"

CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET", "").strip()
CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "").strip()

handler = WebhookHandler(CHANNEL_SECRET)

def get_messaging_api():
    token = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", CHANNEL_ACCESS_TOKEN).strip()
    config = Configuration(access_token=token)
    api_client = ApiClient(config)
    return MessagingApi(api_client)

# ==========================================
# FLEX MESSAGE BUILDERS (Labels <= 20 Chars)
# ==========================================

def get_store_location_flex(user_id=""):
    booking_home_url = f"{BASE_URL}/form/booking?loc=home"
    if user_id:
        booking_home_url += f"&userId={user_id}"

    # Bubble 1: ศูนย์ราชการ อาคาร B
    bubble_gov = {
        "type": "bubble",
        "hero": {
            "type": "image",
            "url": f"{BASE_URL}/static/images/bg_hoya_blue.jpg",
            "size": "full",
            "aspectRatio": "20:13",
            "aspectMode": "cover"
        },
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#059669",
            "contents": [
                {"type": "text", "text": "🏢 สาขา 1 (ร้านประจำ)", "weight": "bold", "color": "#D1FAE5", "size": "xs"},
                {"type": "text", "text": "ศูนย์ราชการ อาคาร B", "weight": "bold", "color": "#FFFFFF", "size": "xl", "margin": "xs"}
            ]
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "box",
                    "layout": "vertical",
                    "spacing": "xs",
                    "contents": [
                        {"type": "text", "text": "📍 พิกัดร้านในอาคาร:", "size": "xs", "color": "#059669", "weight": "bold"},
                        {"type": "text", "text": "ชั้นล่าง (โซน Million Mall ตรงข้าม AIS)", "size": "sm", "weight": "bold", "color": "#111111"},
                        {"type": "text", "text": "ศูนย์ราชการเฉลิมพระเกียรติฯ อาคาร B ถ.แจ้งวัฒนะ", "size": "xs", "color": "#555555", "wrap": True}
                    ]
                },
                {"type": "separator", "margin": "xs"},
                {
                    "type": "box",
                    "layout": "vertical",
                    "spacing": "xs",
                    "contents": [
                        {"type": "text", "text": "⏰ เวลาทำการ:", "size": "xs", "color": "#059669", "weight": "bold"},
                        {"type": "text", "text": "จันทร์ - ศุกร์ ตามเวลาราชการ", "size": "xs", "color": "#333333"},
                        {"type": "text", "text": "(ทางร้านเปิดบริการ 08:30 - 15:00 น.)", "size": "xs", "color": "#E11D48", "weight": "bold"}
                    ]
                },
                {"type": "separator", "margin": "xs"},
                {
                    "type": "box",
                    "layout": "vertical",
                    "spacing": "xs",
                    "contents": [
                        {"type": "text", "text": "✨ สะดวก รวดเร็ว รอรับแว่นได้ใน 20-30 นาที", "size": "xs", "color": "#059669", "weight": "bold"}
                    ]
                }
            ]
        },
        "footer": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#059669",
                    "height": "sm",
                    "action": {
                        "type": "uri",
                        "label": "🗺️ แผนที่ศูนย์ราชการ",
                        "uri": "https://maps.app.goo.gl/RWCdTXF3HJiSskis9"
                    }
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "uri",
                        "label": "📞 โทรหาคุณนก",
                        "uri": "tel:0854336699"
                    }
                }
            ]
        }
    }

    # Bubble 2: สตูดิโอที่บ้าน The Plant-Light ติวานนท์-รังสิต
    bubble_home = {
        "type": "bubble",
        "hero": {
            "type": "image",
            "url": f"{BASE_URL}/static/images/bg_clinic_exam.jpg",
            "size": "full",
            "aspectRatio": "20:13",
            "aspectMode": "cover"
        },
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#4338CA",
            "contents": [
                {"type": "text", "text": "🏡 สาขา 2: สตูดิโอส่วนตัว (Home VIP)", "weight": "bold", "color": "#E0E7FF", "size": "xs"},
                {"type": "text", "text": "The Plant-Light ติวานนท์", "weight": "bold", "color": "#FFFFFF", "size": "lg", "margin": "xs"}
            ]
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "box",
                    "layout": "vertical",
                    "spacing": "xs",
                    "contents": [
                        {"type": "text", "text": "📍 พิกัดสตูดิโอที่บ้าน:", "size": "xs", "color": "#4338CA", "weight": "bold"},
                        {"type": "text", "text": "บ้านเลขที่ 99/263 (ม.The Plant-Light)", "size": "sm", "weight": "bold", "color": "#111111"},
                        {"type": "text", "text": "ถ.ติวานนท์-รังสิต อ.เมือง จ.ปทุมธานี", "size": "xs", "color": "#555555", "wrap": True}
                    ]
                },
                {"type": "separator", "margin": "xs"},
                {
                    "type": "box",
                    "layout": "vertical",
                    "spacing": "xs",
                    "contents": [
                        {"type": "text", "text": "👑 จุดเด่นการตรวจที่บ้าน:", "size": "xs", "color": "#4338CA", "weight": "bold"},
                        {"type": "text", "text": "• ตรวจวัดสายตาละเอียดแบบ Private 1 ต่อ 1", "size": "xs", "color": "#333333"},
                        {"type": "text", "text": "• เงียบสงบ ไม่ต้องรอคิว ที่จอดรถสะดวกสบาย", "size": "xs", "color": "#333333"},
                        {"type": "text", "text": "• เปิดบริการทุกวัน (รวม ส.-อา. และช่วงเย็น)", "size": "xs", "color": "#4338CA", "weight": "bold"},
                        {"type": "text", "text": "• กรุณานัดหมายเวลาล่วงหน้าเพื่อการดูแลที่ดีที่สุด", "size": "xs", "color": "#64748B"}
                    ]
                }
            ]
        },
        "footer": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#4338CA",
                    "height": "sm",
                    "action": {
                        "type": "uri",
                        "label": "📅 นัดคิวตรวจที่บ้าน",
                        "uri": booking_home_url
                    }
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "uri",
                        "label": "🗺️ แผนที่บ้านรังสิต",
                        "uri": "https://maps.app.goo.gl/4PYEPsbsrqpmZeXy6?g_st=al"
                    }
                },
                {
                    "type": "button",
                    "style": "link",
                    "height": "sm",
                    "action": {
                        "type": "uri",
                        "label": "📞 โทรหาคุณเสถียร",
                        "uri": "tel:0923937770"
                    }
                }
            ]
        }
    }

    carousel = {
        "type": "carousel",
        "contents": [bubble_gov, bubble_home]
    }
    return FlexMessage(alt_text="พิกัดร้าน เสถียรการแว่น (ศูนย์ราชการ อาคาร B & สตูดิโอติวานนท์-รังสิต)", contents=FlexContainer.from_json(json.dumps(carousel)))


BASE_URL = os.getenv("BASE_URL", "https://sathien-optics-bot.onrender.com").rstrip("/")
def get_tracking_flex(order=None, user_id=""):
    if order:
        status_color = "#10B981" if "เสร็จ" in order['status'] or "จัดส่ง" in order['status'] else "#F59E0B"
        bubble_json = {
            "type": "bubble",
            "hero": {
                "type": "image",
                "url": f"{BASE_URL}/static/images/bg_manee_frames.jpg",
                "size": "full",
                "aspectRatio": "20:13",
                "aspectMode": "cover"
            },
            "header": {
                "type": "box",
                "layout": "vertical",
                "backgroundColor": "#2563EB",
                "contents": [
                    {"type": "text", "text": "📦 ข้อมูลออเดอร์แว่นตา", "weight": "bold", "color": "#DBEAFE", "size": "md"},
                    {"type": "text", "text": order['order_no'], "weight": "bold", "color": "#FFFFFF", "size": "lg", "margin": "xs"}
                ]
            },
            "body": {
                "type": "box",
                "layout": "vertical",
                "spacing": "md",
                "contents": [
                    {
                        "type": "box",
                        "layout": "vertical",
                        "contents": [
                            {"type": "text", "text": "ชื่อผู้รับ:", "size": "xs", "color": "#888888"},
                            {"type": "text", "text": order['customer_name'], "size": "sm", "weight": "bold", "color": "#111111"}
                        ]
                    },
                    {
                        "type": "box",
                        "layout": "vertical",
                        "contents": [
                            {"type": "text", "text": "สถานะปัจจุบัน:", "size": "xs", "color": "#888888"},
                            {"type": "text", "text": order['status'], "size": "md", "weight": "bold", "color": status_color}
                        ]
                    },
                    *(
                        [{
                            "type": "box",
                            "layout": "vertical",
                            "contents": [
                                {"type": "text", "text": "เลขพัสดุ Flash Express:", "size": "xs", "color": "#888888"},
                                {"type": "text", "text": order['tracking_no'], "size": "sm", "weight": "bold", "color": "#2563EB"}
                            ]
                        }] if order.get('tracking_no') else []
                    ),
                    {"type": "separator"},
                    {"type": "text", "text": f"ที่อยู่จัดส่ง: {order['address']}", "size": "xs", "color": "#666666", "wrap": True}
                ]
            },
            "footer": {
                "type": "box",
                "layout": "vertical",
                "contents": [
                    {
                        "type": "button",
                        "style": "secondary",
                        "action": {
                            "type": "uri",
                            "label": "📞 โทรหาคุณนก",
                            "uri": "tel:0854336699"
                        }
                    }
                ]
            }
        }
        return FlexMessage(alt_text=f"สถานะออเดอร์ {order['order_no']}", contents=FlexContainer.from_json(json.dumps(bubble_json)))

    # Default order tracking menu
    address_url = f"{BASE_URL}/form/address"
    if user_id:
        address_url += f"?userId={user_id}"

    bubble_json = {
        "type": "bubble",
        "hero": {
            "type": "image",
            "url": f"{BASE_URL}/static/images/bg_manee_frames.jpg",
            "size": "full",
            "aspectRatio": "20:13",
            "aspectMode": "cover"
        },
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#2563EB",
            "contents": [
                {"type": "text", "text": "🚚 จัดส่งแว่นตาถึงบ้าน", "weight": "bold", "color": "#DBEAFE", "size": "md"},
                {"type": "text", "text": "ติดตามแว่น / กรอกที่อยู่", "weight": "bold", "color": "#FFFFFF", "size": "xl", "margin": "xs"}
            ]
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "md",
            "contents": [
                {
                    "type": "text",
                    "text": "1. แตะปุ่ม 'กรอกที่อยู่จัดส่ง' ด้านล่าง เพื่อให้ร้านจัดส่งแว่นให้ถึงบ้านฟรีครับ",
                    "size": "sm",
                    "color": "#334155",
                    "wrap": True
                },
                {"type": "separator"},
                {
                    "type": "text",
                    "text": "2. หากต้องการเช็กสถานะ เพียงพิมพ์ 'เบอร์โทรศัพท์' ของคุณในแชทนี้ ระบบจะดึงสถานะให้ทันทีครับ 👓",
                    "size": "sm",
                    "color": "#2563EB",
                    "weight": "bold",
                    "wrap": True
                }
            ]
        },
        "footer": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#2563EB",
                    "action": {
                        "type": "uri",
                        "label": "📝 กรอกที่อยู่จัดส่ง",
                        "uri": address_url
                    }
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "action": {
                        "type": "uri",
                        "label": "📞 โทรหาคุณนก",
                        "uri": "tel:0854336699"
                    }
                }
            ]
        }
    }
    return FlexMessage(alt_text="ติดตามแว่นตาและพัสดุ เสถียรการแว่น", contents=FlexContainer.from_json(json.dumps(bubble_json)))


# BASE_URL is defined above as os.getenv("BASE_URL", "https://sathien-optics-bot.onrender.com")

def build_prescription_bubble(rx, base_url=BASE_URL):
    p_name = rx.get("patient_name") or rx.get("customer_name") or "คุณลูกค้า"
    c_name = rx.get("customer_name") or p_name
    relation = rx.get("relation") or "เจ้าของบัญชี"
    examiner = rx.get("examiner") or "คุณเสถียร"
    exam_date = rx.get("exam_date") or "-"
    phone = rx.get("phone") or ""
    sph_r = rx.get("sph_r") or "-"
    cyl_r = rx.get("cyl_r") or "-"
    axis_r = rx.get("axis_r") or "-"
    add_r = rx.get("add_r") or "-"
    sph_l = rx.get("sph_l") or "-"
    cyl_l = rx.get("cyl_l") or "-"
    axis_l = rx.get("axis_l") or "-"
    add_l = rx.get("add_l") or "-"
    pd = rx.get("pd") or "-"
    notes = rx.get("notes") or ""
    image_url = rx.get("image_url") or ""

    r_details = f"สั้น/ยาว: {sph_r} | เอียง: {cyl_r}"
    if axis_r and axis_r != "-":
        r_details += f" | องศา: {axis_r}°"
    if add_r and add_r != "-":
        r_details += f" | ADD: {add_r}"

    l_details = f"สั้น/ยาว: {sph_l} | เอียง: {cyl_l}"
    if axis_l and axis_l != "-":
        l_details += f" | องศา: {axis_l}°"
    if add_l and add_l != "-":
        l_details += f" | ADD: {add_l}"

    header_contents = [
        {"type": "text", "text": f"👓 สมาชิก: {relation}", "weight": "bold", "size": "xs", "color": "#DDD6FE"},
        {"type": "text", "text": f"👤 {p_name}", "weight": "bold", "size": "xl", "color": "#FFFFFF", "margin": "xs"},
    ]
    if c_name and c_name != p_name:
        header_contents.append({"type": "text", "text": f"📱 ลูกค้า: {c_name} ({phone})", "size": "xs", "color": "#E9D5FF", "margin": "xs"})
    elif phone:
        header_contents.append({"type": "text", "text": f"📱 เบอร์ติดต่อ: {phone}", "size": "xs", "color": "#E9D5FF", "margin": "xs"})
    header_contents.append({"type": "text", "text": f"📅 วันที่ตรวจ: {exam_date} • 👨‍⚕️ ช่าง: {examiner}", "size": "xxs", "color": "#DDD6FE", "margin": "xs"})

    bubble = {
        "type": "bubble",
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#6D28D9",
            "paddingAll": "lg",
            "contents": header_contents
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "md",
            "contents": [
                {
                    "type": "box",
                    "layout": "vertical",
                    "backgroundColor": "#F8FAFC",
                    "cornerRadius": "md",
                    "paddingAll": "md",
                    "contents": [
                        {"type": "text", "text": "👁️ ตาขวา (R / OD)", "weight": "bold", "size": "sm", "color": "#1E293B"},
                        {"type": "text", "text": r_details, "size": "xs", "color": "#475569", "margin": "xs", "wrap": True},
                        {"type": "separator", "margin": "sm"},
                        {"type": "text", "text": "👁️ ตาซ้าย (L / OS)", "weight": "bold", "size": "sm", "color": "#1E293B", "margin": "sm"},
                        {"type": "text", "text": l_details, "size": "xs", "color": "#475569", "margin": "xs", "wrap": True},
                        {"type": "separator", "margin": "sm"},
                        {"type": "text", "text": f"📏 ระยะตาดำ (PD): {pd}", "weight": "bold", "size": "xs", "color": "#0284C7", "margin": "sm"}
                    ]
                }
            ]
        }
    }

    if notes:
        bubble["body"]["contents"].append({
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#FAF5FF",
            "cornerRadius": "md",
            "paddingAll": "sm",
            "contents": [
                {"type": "text", "text": f"📝 หมายเหตุเลนส์: {notes}", "size": "xs", "color": "#6D28D9", "wrap": True}
            ]
        })

    if image_url and image_url.startswith("http"):
        bubble["hero"] = {
            "type": "image",
            "url": image_url,
            "size": "full",
            "aspectRatio": "16:9",
            "aspectMode": "cover",
            "action": {
                "type": "uri",
                "label": "ดูสลิปเต็ม",
                "uri": image_url
            }
        }

    footer_buttons = []
    if image_url and image_url.startswith("http"):
        footer_buttons.append({
            "type": "button",
            "style": "secondary",
            "height": "sm",
            "action": {
                "type": "uri",
                "label": "🔎 ดูรูปสลิปเต็ม",
                "uri": image_url
            }
        })

    consult_text = f"สนใจตัดแว่นของ {p_name}"[:20]
    footer_buttons.append({
        "type": "button",
        "style": "primary",
        "color": "#7C3AED",
        "height": "sm",
        "action": {
            "type": "message",
            "label": "💬 ปรึกษาตัดแว่นซ้ำ",
            "text": consult_text
        }
    })
    footer_buttons.append({
        "type": "button",
        "style": "link",
        "height": "sm",
        "action": {
            "type": "uri",
            "label": "📞 โทรหาคุณเสถียร",
            "uri": "tel:0923937770"
        }
    })

    bubble["footer"] = {
        "type": "box",
        "layout": "vertical",
        "spacing": "sm",
        "contents": footer_buttons
    }

    return bubble

def get_promotion_flex():
    return build_promotion_carousel(database.get_customer_promotions())

def _legacy_promotion_flex():
    promos = database.get_active_promotions()
    if not promos:
        return TextMessage(text="👓 แพ็กเกจแว่นตายอดนิยม เสถียรการแว่น:\n\n• ชุดกรอบแว่นแฟชั่นน้ำหนักเบา (เลือกได้ทั้งร้าน)\n• ชุดเลนส์ Blue Block ถนอมสายตาหน้าจอคอม/มือถือ\n• ชุดเลนส์ Auto Photochromic ออกแดดเปลี่ยนสีอัจฉริยะ\n• ชุดเลนส์โปรเกรสซีฟ ไร้รอยต่อ ชัดครบทุกระยะ\n\n✨ บริการตรวจวัดสายตาฟรีด้วยระบบคอมพิวเตอร์\n📞 ปรึกษาคุณนก: 085-433-6699 หรือคุณเสถียร: 092-393-7770 ได้เลยครับ")

    bubbles = []
    for p in promos[:10]:
        title = p.get("title", "ชุดตัดแว่น")
        tag = p.get("tag", "✨ คุณภาพพรีเมียม")
        color = p.get("color", "#059669")
        raw_details = p.get("details", "")

        detail_lines = [d.strip() for d in raw_details.split("\n") if d.strip()]
        body_contents = []
        for line in detail_lines:
            body_contents.append({
                "type": "text",
                "text": line,
                "size": "xs",
                "color": "#334155",
                "wrap": True
            })

        bubble = {
            "type": "bubble",
            "header": {
                "type": "box",
                "layout": "vertical",
                "backgroundColor": color,
                "paddingAll": "lg",
                "contents": [
                    {"type": "text", "text": tag, "weight": "bold", "size": "xs", "color": "#FEF08A"},
                    {"type": "text", "text": title, "weight": "bold", "size": "xl", "color": "#FFFFFF", "margin": "xs"},
                    {"type": "text", "text": "กรอบพร้อมเลนส์ • ตรวจวัดสายตาฟรี", "weight": "bold", "size": "sm", "color": "#FEF08A", "margin": "xs"}
                ]
            },
            "body": {
                "type": "box",
                "layout": "vertical",
                "spacing": "sm",
                "contents": body_contents
            },
            "footer": {
                "type": "box",
                "layout": "vertical",
                "spacing": "sm",
                "contents": [
                    {
                        "type": "button",
                        "style": "primary",
                        "color": color,
                        "height": "sm",
                        "action": {
                            "type": "message",
                            "label": "💬 ปรึกษาคุณนก",
                            "text": f"สนใจ{title} ครับ"[:20]
                        }
                    },
                    {
                        "type": "button",
                        "style": "secondary",
                        "height": "sm",
                        "action": {
                            "type": "uri",
                            "label": "📍 พิกัดร้าน อาคาร B",
                            "uri": "https://maps.app.goo.gl/RWCdTXF3HJiSskis9"
                        }
                    }
                ]
            }
        }

        img_url = p.get("image_url")
        if img_url:
            full_img_url = f"{BASE_URL}{img_url}" if img_url.startswith("/") else img_url
            bubble["hero"] = {
                "type": "image",
                "url": full_img_url,
                "size": "full",
                "aspectRatio": "20:13",
                "aspectMode": "cover"
            }
        bubbles.append(bubble)

    carousel_json = {
        "type": "carousel",
        "contents": bubbles
    }
    return FlexMessage(alt_text="แพ็กเกจแว่นตายอดนิยม เสถียรการแว่น", contents=FlexContainer.from_json(json.dumps(carousel_json)))

def get_prescription_flex(user_id=None, phone=None):
    if user_id or phone:
        try:
            saved_rxs = database.get_prescriptions_by_user(user_id=user_id, phone=phone)
            if saved_rxs:
                bubbles = []
                for rx in saved_rxs[:5]:
                    b = build_prescription_bubble(rx, base_url=BASE_URL)
                    bubbles.append(b)
                if len(bubbles) == 1:
                    return FlexMessage(
                        alt_text=f"👓 สลิปผลตรวจวัดสายตา: {saved_rxs[0].get('patient_name', 'คุณลูกค้า')}",
                        contents=FlexContainer.from_json(json.dumps(bubbles[0]))
                    )
                else:
                    carousel = {
                        "type": "carousel",
                        "contents": bubbles
                    }
                    return FlexMessage(
                        alt_text=f"👓 สลิปผลตรวจวัดสายตา ({len(bubbles)} รายการ)",
                        contents=FlexContainer.from_json(json.dumps(carousel))
                    )
        except Exception as err:
            print(f"[WARN] Failed to fetch user prescriptions for flex: {err}")

    bubble_json = {
        "type": "bubble",
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#7C3AED",
            "contents": [
                {"type": "text", "text": "👓 เสถียรการแว่น", "weight": "bold", "color": "#DDD6FE", "size": "sm"},
                {"type": "text", "text": "ขอประวัติ & สลิปสายตา", "weight": "bold", "color": "#FFFFFF", "size": "xl", "margin": "xs"}
            ]
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "md",
            "contents": [
                {
                    "type": "text",
                    "text": "📄 ต้องการรูปสลิปผลวัดสายตาคอมพิวเตอร์ หรือเช็คค่าสายตาเดิม:",
                    "size": "sm",
                    "color": "#1E293B",
                    "weight": "bold",
                    "wrap": True
                },
                {
                    "type": "box",
                    "layout": "vertical",
                    "backgroundColor": "#FAF5FF",
                    "cornerRadius": "md",
                    "paddingAll": "md",
                    "contents": [
                        {"type": "text", "text": "💬 สะดวก รวดเร็ว ช่างส่งรูปให้ตรงๆ:", "size": "xs", "weight": "bold", "color": "#7C3AED"},
                        {"type": "text", "text": "เพียงพิมพ์แจ้งชื่อ หรือ เบอร์โทร ทิ้งไว้ในแชทนี้ได้เลยครับ ทางร้านจะค้นใบประวัติและถ่ายรูปสลิปส่งให้ในแชทนี้ทันทีครับ 😊", "size": "xs", "color": "#6D28D9", "wrap": True, "margin": "xs"}
                    ]
                },
                {
                    "type": "text",
                    "text": "🏬 หรือแวะมาตรวจวัดสายตาใหม่ฟรีด้วยระบบคอมพิวเตอร์ได้ที่ ศูนย์ราชการ อาคาร B ชั้นล่าง ตรงข้าม AIS ครับ",
                    "size": "xs",
                    "color": "#64748B",
                    "wrap": True
                }
            ]
        },
        "footer": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#7C3AED",
                    "height": "sm",
                    "action": {
                        "type": "uri",
                        "label": "📞 โทรหาคุณนก",
                        "uri": "tel:0854336699"
                    }
                },
                {
                    "type": "button",
                    "style": "link",
                    "height": "sm",
                    "action": {
                        "type": "uri",
                        "label": "📞 โทรหาคุณเสถียร",
                        "uri": "tel:0923937770"
                    }
                }
            ]
        }
    }
    return FlexMessage(alt_text="ขอประวัติสลิปสายตา เสถียรการแว่น", contents=FlexContainer.from_json(json.dumps(bubble_json)))


def get_appointment_flex(user_id=""):
    booking_url = f"{BASE_URL}/form/booking"
    if user_id:
        booking_url += f"?userId={user_id}"

    bubble_json = {
        "type": "bubble",
        "hero": {
            "type": "image",
            "url": f"{BASE_URL}/static/images/bg_clinic_exam.jpg",
            "size": "full",
            "aspectRatio": "20:13",
            "aspectMode": "cover"
        },
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#4338CA",
            "contents": [
                {"type": "text", "text": "👓 เสถียรการแว่น", "weight": "bold", "color": "#E0E7FF", "size": "xs"},
                {"type": "text", "text": "นัดตรวจวัดสายตาละเอียด", "weight": "bold", "color": "#FFFFFF", "size": "xl", "margin": "xs"}
            ]
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "text",
                    "text": "เลือกสถานที่ตรวจวัดสายตาที่สะดวกได้เลยครับ:",
                    "weight": "bold",
                    "size": "sm",
                    "color": "#1E293B"
                },
                {
                    "type": "box",
                    "layout": "vertical",
                    "backgroundColor": "#EEF2FF",
                    "cornerRadius": "md",
                    "paddingAll": "sm",
                    "borderColor": "#C7D2FE",
                    "borderWidth": "light",
                    "contents": [
                        {"type": "text", "text": "🏡 1. สตูดิโอที่บ้าน (ติวานนท์-รังสิต ปทุมธานี):", "size": "xs", "weight": "bold", "color": "#3730A3"},
                        {"type": "text", "text": "• ตรวจ Private 1 ต่อ 1 เงียบสงบ ไม่ต้องรอคิว\n• เหมาะกับเลนส์โปรเกรสซีฟ หรือพาครอบครัวมาตรวจ\n• เปิดทุกวัน (รวม ส.-อา. และช่วงเย็น) นัดล่วงหน้า", "size": "xs", "color": "#4B5563", "wrap": True, "margin": "xs"}
                    ]
                },
                {
                    "type": "box",
                    "layout": "vertical",
                    "backgroundColor": "#ECFDF5",
                    "cornerRadius": "md",
                    "paddingAll": "sm",
                    "borderColor": "#A7F3D0",
                    "borderWidth": "light",
                    "contents": [
                        {"type": "text", "text": "🏢 2. ศูนย์ราชการ อาคาร B (แจ้งวัฒนะ):", "size": "xs", "weight": "bold", "color": "#065F46"},
                        {"type": "text", "text": "• ชั้นล่าง โซน Million Mall ตรงข้าม AIS\n• จันทร์ - ศุกร์ 08:30 - 15:00 น. (Walk-in ได้เลย)", "size": "xs", "color": "#4B5563", "wrap": True, "margin": "xs"}
                    ]
                }
            ]
        },
        "footer": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#4338CA",
                    "height": "sm",
                    "action": {
                        "type": "uri",
                        "label": "📅 จองคิวนัดตรวจสายตา",
                        "uri": booking_url
                    }
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "uri",
                        "label": "📞 โทรนัดคุณเสถียร",
                        "uri": "tel:0923937770"
                    }
                },
                {
                    "type": "button",
                    "style": "link",
                    "height": "sm",
                    "action": {
                        "type": "uri",
                        "label": "📞 โทรนัดคุณนก",
                        "uri": "tel:0854336699"
                    }
                }
            ]
        }
    }
    return FlexMessage(alt_text="นัดตรวจวัดสายตา เสถียรการแว่น (ที่บ้านรังสิต & ศูนย์ราชการ)", contents=FlexContainer.from_json(json.dumps(bubble_json)))


def build_appointment_alert_flex(booking):
    booking_no = booking.get("booking_no", "-")
    name = booking.get("customer_name", "-")
    phone = booking.get("phone", "-")
    loc = booking.get("preferred_location", "สตูดิโอที่บ้าน")
    b_date = booking.get("booking_date", "-")
    b_time = booking.get("booking_time", "-")
    service = booking.get("service_type", "ตรวจวัดสายตาประกอบแว่น")
    notes = booking.get("notes", "")

    call_label = f"📞 โทรหา {name}"
    if len(call_label) > 20:
        call_label = call_label[:20]

    bubble = {
        "type": "bubble",
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#4338CA",
            "contents": [
                {"type": "text", "text": "🔔 มีการนัดหมายตรวจสายตา!", "weight": "bold", "color": "#E0E7FF", "size": "sm"},
                {"type": "text", "text": f"นัดหมาย #{booking_no}", "weight": "bold", "color": "#FFFFFF", "size": "xl", "margin": "xs"}
            ]
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "box",
                    "layout": "vertical",
                    "backgroundColor": "#EEF2FF",
                    "cornerRadius": "md",
                    "paddingAll": "md",
                    "contents": [
                        {"type": "text", "text": f"👤 คุณ: {name}", "weight": "bold", "size": "md", "color": "#312E81"},
                        {"type": "text", "text": f"📞 โทร: {phone}", "weight": "bold", "size": "sm", "color": "#1E293B", "margin": "xs"},
                        {"type": "separator", "margin": "sm"},
                        {"type": "text", "text": f"📍 สถานที่: {loc}", "weight": "bold", "size": "xs", "color": "#4338CA", "margin": "sm", "wrap": True},
                        {"type": "text", "text": f"📅 วันที่: {b_date} ({b_time})", "size": "xs", "color": "#1E293B", "weight": "bold", "margin": "xs"},
                        {"type": "text", "text": f"🎯 บริการ: {service}", "size": "xs", "color": "#475569", "margin": "xs", "wrap": True},
                        {"type": "text", "text": f"📝 หมายเหตุ: {notes}", "size": "xs", "color": "#64748B", "margin": "xs", "wrap": True} if notes else {"type": "text", "text": "📝 หมายเหตุ: -", "size": "xs", "color": "#64748B", "margin": "xs"}
                    ]
                }
            ]
        },
        "footer": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#4338CA",
                    "height": "sm",
                    "action": {
                        "type": "uri",
                        "label": call_label,
                        "uri": f"tel:{phone}"
                    }
                }
            ]
        }
    }
    return FlexMessage(alt_text=f"🔔 [นัดหมายใหม่] {name} ({phone}) - {loc}", contents=FlexContainer.from_json(json.dumps(bubble)))


def build_order_alert_flex(order):
    order_no = order.get("order_no", "-")
    name = order.get("customer_name", "-")
    phone = order.get("phone", "-")
    address = order.get("address", "-")
    details = order.get("order_details", "ตัดประกอบแว่นตา")

    call_label = f"📞 โทรหา {name}"
    if len(call_label) > 20:
        call_label = call_label[:20]

    bubble = {
        "type": "bubble",
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#DC2626",
            "contents": [
                {"type": "text", "text": "🚨 มีออเดอร์ใหม่จัดส่ง!", "weight": "bold", "color": "#FEE2E2", "size": "sm"},
                {"type": "text", "text": f"ออเดอร์ #{order_no}", "weight": "bold", "color": "#FFFFFF", "size": "xl", "margin": "xs"}
            ]
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "box",
                    "layout": "vertical",
                    "backgroundColor": "#FEF2F2",
                    "cornerRadius": "md",
                    "paddingAll": "md",
                    "contents": [
                        {"type": "text", "text": f"👤 คุณ: {name}", "weight": "bold", "size": "md", "color": "#991B1B"},
                        {"type": "text", "text": f"📞 โทร: {phone}", "weight": "bold", "size": "sm", "color": "#1E293B", "margin": "xs"},
                        {"type": "separator", "margin": "sm"},
                        {"type": "text", "text": "🏠 ที่อยู่จัดส่ง:", "size": "xs", "weight": "bold", "color": "#64748B", "margin": "sm"},
                        {"type": "text", "text": address, "size": "xs", "color": "#334155", "wrap": True, "margin": "xs"},
                        {"type": "separator", "margin": "sm"},
                        {"type": "text", "text": f"👓 รายละเอียด: {details}", "size": "xs", "color": "#475569", "wrap": True, "margin": "sm"}
                    ]
                }
            ]
        },
        "footer": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#DC2626",
                    "height": "sm",
                    "action": {
                        "type": "uri",
                        "label": call_label,
                        "uri": f"tel:{phone}"
                    }
                }
            ]
        }
    }
    return FlexMessage(alt_text=f"🚨 [มีออเดอร์ใหม่] {name} ({phone})", contents=FlexContainer.from_json(json.dumps(bubble)))


def build_prescription_alert_flex(user_msg, user_id="", user_name=""):
    bubble = {
        "type": "bubble",
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#7C3AED",
            "contents": [
                {"type": "text", "text": "📄 ลูกค้าทักขอสลิปสายตา!", "weight": "bold", "color": "#EDE9FE", "size": "sm"},
                {"type": "text", "text": "แจ้งเตือนคุณเสถียร/คุณนก", "weight": "bold", "color": "#FFFFFF", "size": "xl", "margin": "xs"}
            ]
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "box",
                    "layout": "vertical",
                    "backgroundColor": "#F5F3FF",
                    "cornerRadius": "md",
                    "paddingAll": "md",
                    "contents": [
                        {"type": "text", "text": f"👤 ผู้ทัก: {user_name if user_name else 'ลูกค้าใน LINE'}", "weight": "bold", "size": "sm", "color": "#5B21B6"},
                        {"type": "text", "text": f"💬 ข้อความ: \"{user_msg}\"", "size": "xs", "color": "#1E293B", "wrap": True, "margin": "xs"},
                        {"type": "separator", "margin": "sm"},
                        {"type": "text", "text": "💡 ลูกค้าต้องการดูสลิปผลวัดสายตาเดิม หรือขอใบประวัติ คุณนก/คุณเสถียรสามารถค้นใบวัดสายตา แล้วถ่ายรูปส่งให้ในแชทนี้ได้เลยครับ 😊", "size": "xs", "color": "#6D28D9", "wrap": True, "margin": "sm"}
                    ]
                }
            ]
        }
    }
    return FlexMessage(alt_text=f"📄 [ลูกค้าขอสลิปสายตา] {user_msg[:30]}", contents=FlexContainer.from_json(json.dumps(bubble)))


def notify_all_admins(alert_text, flex_message=None):
    """
    Sends instant push alert to all registered admin LINE accounts.
    Disabled by default to save the LINE free message quota (set ADMIN_LINE_ALERTS=on).
    """
    if not ADMIN_LINE_ALERTS:
        return 0
    try:
        admins = database.get_active_admin_subscribers()
        if not admins:
            print("[INFO] No active admin subscribers registered.")
            return 0

        messaging_api = get_messaging_api()
        count = 0
        for admin in admins:
            uid = admin.get("line_user_id")
            if not uid or uid.startswith("Utest_"):
                continue
            try:
                if alert_text and flex_message:
                    msgs = [TextMessage(text=alert_text), flex_message]
                elif flex_message:
                    msgs = [flex_message]
                else:
                    msgs = [TextMessage(text=alert_text)]
                messaging_api.push_message(
                    PushMessageRequest(
                        to=uid,
                        messages=msgs
                    )
                )
                count += 1
                print(f"[SUCCESS] Pushed admin alert to {admin.get('name', 'Admin')} ({uid[:8]}...)")
            except Exception as err:
                print(f"[WARN] Failed to push to admin {uid}: {err}")
        return count
    except Exception as e:
        print(f"[ERROR] notify_all_admins failed: {e}")
        return 0


_admin_request_times = {}  # user_id -> last time they sent #แอดมิน

def get_reply_for_text(user_msg, user_id=""):
    # Record user active state
    if user_id:
        database.record_line_user(user_id)

    msg_clean = user_msg.strip()
    msg_lower = msg_clean.lower()

    # 0. Admin Registration & Alert Subscription (#แอดมิน, #admin, ลงทะเบียนแอดมิน, #เสถียร, #นก)
    if msg_clean.startswith("#แอดมิน") or msg_lower.startswith("#admin") or msg_clean in ["#สมัครแอดมิน", "ลงทะเบียนแอดมิน", "#เสถียร", "#นก"]:
        parts = msg_clean.split(maxsplit=1)
        admin_name = ""
        if len(parts) > 1:
            admin_name = parts[1].strip()
        elif "#เสถียร" in msg_clean:
            admin_name = "คุณเสถียร"
        elif "#นก" in msg_clean:
            admin_name = "คุณนก"
        else:
            try:
                prof = get_messaging_api().get_profile(user_id)
                admin_name = prof.display_name
            except Exception:
                admin_name = "แอดมินร้าน"

        # SECURITY: typing #แอดมิน no longer makes someone an admin by itself.
        # Admins receive customers' names, phones and addresses, so only the shop
        # can approve a new admin (Admin Dashboard > รับแจ้งเตือนแอดมิน).
        existing = [a for a in database.get_all_admin_subscribers() if a.get("line_user_id") == user_id]
        if existing and existing[0].get("is_active"):
            return TextMessage(text=(
                f"✅ บัญชี LINE นี้เป็นแอดมินรับแจ้งเตือนของร้านเสถียรการแว่นอยู่แล้วครับ ({existing[0].get('name', '')})\n\n"
                "ระบบจะส่งแจ้งเตือนเข้ามาที่ LINE นี้ทันทีเมื่อมีนัดหมาย ที่อยู่จัดส่ง หรือคำขอสลิปสายตาใหม่ครับ 🔔"
            ))

        request_alert = (
            "🔐 มีคำขอเป็นแอดมินรับแจ้งเตือนใหม่\n\n"
            f"ชื่อที่แจ้ง: {admin_name}\n"
            f"LINE User ID: {user_id}\n\n"
            "ถ้าเป็นคนของร้านจริง ให้เข้าหน้า Admin Dashboard > แท็บ 'รับแจ้งเตือนแอดมิน' แล้วเพิ่ม User ID นี้ครับ\n"
            "ถ้าไม่รู้จัก ไม่ต้องทำอะไรครับ"
        )
        last = _admin_request_times.get(user_id, 0)
        if time.time() - last > 3600:  # max one request alert per person per hour (anti-spam)
            _admin_request_times[user_id] = time.time()
            notify_all_admins(alert_text=request_alert)
        return TextMessage(text=(
            "📨 ส่งคำขอเป็นแอดมินให้ทางร้านแล้วครับ\n\n"
            "เพื่อความปลอดภัยของข้อมูลลูกค้า คุณเสถียร / คุณนก จะต้องอนุมัติจากหน้าเว็บแอดมินก่อน "
            "เมื่ออนุมัติแล้ว ระบบจะส่งข้อความยืนยันมาที่ LINE นี้ครับ 🙏"
        ))

    if msg_clean in ["#ยกเลิกแอดมิน", "#ยกเลิกรับแจ้งเตือน", "#unsubscribe"]:
        admins = database.get_all_admin_subscribers()
        for a in admins:
            if a["line_user_id"] == user_id:
                # Keep the record (data is never deleted) - just switch alerts off
                database.toggle_admin_subscriber(a["id"], 0)
        return TextMessage(text="🔕 ปิดการรับแจ้งเตือนสำหรับบัญชี LINE นี้เรียบร้อยแล้วครับ หากต้องการเปิดใหม่ ให้ทางร้านเปิดให้จากหน้าเว็บแอดมินครับ")

    # 1. Order status by code or phone: "สถานะ SO-261126-4955" / "สถานะ 0812345678"
    #    (QR on the shop's card pre-fills this). Plain phone numbers in chat are NOT
    #    answered any more - customers send them as part of their delivery address.
    if msg_clean.startswith("สถานะ") or msg_lower.startswith("status"):
        query = msg_clean.split(maxsplit=1)[1] if len(msg_clean.split(maxsplit=1)) > 1 else ""
        return get_tracking_reply(user_id, query)

    # 2. Rich-menu buttons and card buttons send these exact texts.
    #    Only exact commands get an automatic card - normal chat (prices, questions,
    #    anything else) is left for คุณเสถียร / คุณนก to answer themselves.
    command = msg_lower.replace(" ", "")
    MENU_COMMANDS = {
        "โปรโมชั่น": lambda: get_promotion_flex(),
        "โปรโมชัน": lambda: get_promotion_flex(),
        "พิกัดบูทสัปดาห์นี้": lambda: get_booth_location_flex(),
        "ตารางบูท": lambda: get_booth_location_flex(),
        "บริการหลังการขาย": lambda: get_service_care_flex(),
        "ติดตามแว่น/พัสดุ": lambda: get_tracking_reply(user_id),
        "ติดตามพัสดุ": lambda: get_tracking_reply(user_id),
        "ติดตามแว่น": lambda: get_tracking_reply(user_id),
        "เช็กสถานะแว่น": lambda: get_tracking_reply(user_id),
        "โทรติดต่อร้าน": lambda: get_contact_flex(),
        "ติดต่อร้าน": lambda: get_contact_flex(),
        "แผนที่ร้าน": lambda: get_store_location_flex(user_id=user_id),
        "นัดตรวจสายตา": lambda: get_appointment_flex(user_id=user_id),
        "จองคิว": lambda: get_appointment_flex(user_id=user_id),
    }
    if command in MENU_COMMANDS:
        return MENU_COMMANDS[command]()

    # 3. Prescription slip request: show the customer's saved slips AND alert the shop
    if command in ["ขอสลิปสายตา", "สลิปสายตา", "ขอใบวัดสายตา"] or (
        len(msg_clean) <= 40 and any(k in msg_clean for k in ["ขอสลิป", "ขอใบวัด", "ขอค่าสายตา", "ขอประวัติสายตา"])
    ):
        try:
            user_display_name = ""
            if user_id:
                try:
                    prof = get_messaging_api().get_profile(user_id)
                    user_display_name = prof.display_name
                except Exception:
                    pass
            rx_alert_flex = build_prescription_alert_flex(user_msg, user_id=user_id, user_name=user_display_name)
            notify_all_admins(
                alert_text=f"📄 [ลูกค้าขอสลิปสายตา] {user_display_name or 'ลูกค้า'}: \"{user_msg}\"",
                flex_message=rx_alert_flex
            )
        except Exception as e:
            print(f"[WARN] Failed to trigger prescription alert to admins: {e}")
        return get_prescription_flex(user_id=user_id)

    # 4. Everything else: no automatic reply. The shop answers personally in LINE OA.
    return None

# ==========================================
# WEB & API ROUTES
# ==========================================

UPLOAD_FOLDER = os.path.join(os.path.dirname(__file__), "static", "prescriptions")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
PROMOTIONS_FOLDER = os.path.join(os.path.dirname(__file__), "static", "promotions")
os.makedirs(PROMOTIONS_FOLDER, exist_ok=True)

@app.route("/", methods=["GET"])
def home():
    return redirect("/admin")

@app.route("/form/address", methods=["GET"])
def address_form():
    return render_template("address_form.html")

@app.route("/api/submit_address", methods=["POST"])
def submit_address():
    data = request.json or {}
    name = data.get("customer_name", "").strip()
    phone = data.get("phone", "").strip()
    addr = data.get("address", "").strip()
    details = data.get("order_details", "").strip()
    user_id = data.get("userId", "").strip()

    # PRIVACY: no guessing the customer from "latest LINE user" (sent data to the wrong person)

    if not name or not phone or not addr:
        return jsonify({"status": "error", "message": "กรุณากรอกข้อมูลให้ครบถ้วน"}), 400

    order_no = database.create_order(user_id, name, phone, addr, details)
    if user_id:
        database.link_user_phone(phone, user_id)

    # Confirmation push is opt-in (saves LINE quota); the web page already shows success
    if user_id and FORM_CONFIRM_PUSH:
        try:
            messaging_api = get_messaging_api()
            confirm_text = (
                f"✅ ร้านเสถียรการแว่นได้รับที่อยู่จัดส่งของคุณเรียบร้อยแล้วครับ!\n\n"
                f"เลขที่ออเดอร์: {order_no}\n"
                f"ผู้รับ: {name}\n"
                f"เบอร์ติดต่อ: {phone}\n"
                f"ที่อยู่: {addr}\n\n"
                f"เมื่อตัดประกอบแว่นเสร็จแล้ว ทางร้านจะแจ้งให้ทราบผ่านแชทนี้ทันทีครับ 👓"
            )
            messaging_api.push_message(PushMessageRequest(to=user_id, messages=[TextMessage(text=confirm_text)]))
        except Exception as e:
            print(f"[WARN] Failed to push confirmation: {e}")

    # Instant admin push notification to Khun Nok and Khun Sathien
    try:
        order_dict = {
            "order_no": order_no,
            "customer_name": name,
            "phone": phone,
            "address": addr,
            "order_details": details
        }
        order_alert_flex = build_order_alert_flex(order_dict)
        notify_all_admins(
            alert_text=f"🚨 [มีออเดอร์ใหม่] คุณ {name} ({phone})\nที่อยู่: {addr}\nรหัส: {order_no}\nรายละเอียด: {details or 'ตัดประกอบแว่นตา'}",
            flex_message=order_alert_flex
        )
    except Exception as alert_err:
        print(f"[WARN] Failed to send admin order push alert: {alert_err}")

    return jsonify({"status": "ok", "order_no": order_no})

@app.route("/form/booking", methods=["GET"])
def booking_form():
    return render_template("booking_form.html")

@app.route("/api/submit_booking", methods=["POST"])
def submit_booking():
    data = request.json or {}
    name = data.get("customer_name", "").strip()
    phone = data.get("phone", "").strip()
    loc = data.get("preferred_location", "สตูดิโอที่บ้าน (The Plant-Light ติวานนท์-รังสิต ปทุมธานี)").strip()
    b_date = data.get("booking_date", "").strip()
    b_time = data.get("booking_time", "").strip()
    service = data.get("service_type", "ตรวจวัดสายตาประกอบแว่น").strip()
    notes = data.get("notes", "").strip()
    user_id = data.get("userId", "").strip()

    # PRIVACY: no guessing the customer from "latest LINE user" (sent data to the wrong person)

    if not name or not phone or not b_date:
        return jsonify({"status": "error", "message": "กรุณากรอกข้อมูลให้ครบถ้วน"}), 400

    booking_no = database.create_appointment(
        line_user_id=user_id,
        customer_name=name,
        phone=phone,
        preferred_location=loc,
        booking_date=b_date,
        booking_time=b_time,
        service_type=service,
        notes=notes
    )
    if user_id:
        database.link_user_phone(phone, user_id)

    # If LINE user ID exists, send push confirmation to customer
    if user_id and FORM_CONFIRM_PUSH:
        try:
            messaging_api = get_messaging_api()
            confirm_text = (
                f"✅ ร้านเสถียรการแว่น ได้รับข้อมูลการนัดหมายของคุณเรียบร้อยแล้วครับ!\n\n"
                f"รหัสนัดหมาย: #{booking_no}\n"
                f"คุณ: {name}\n"
                f"สถานที่: {loc}\n"
                f"วันที่: {b_date} ({b_time})\n"
                f"บริการ: {service}\n\n"
                f"คุณเสถียรหรือคุณนกจะโทรยืนยันเวลาเพื่อเตรียมการต้อนรับอย่างดีที่สุดครับ 👓"
            )
            messaging_api.push_message(PushMessageRequest(to=user_id, messages=[TextMessage(text=confirm_text)]))
        except Exception as e:
            print(f"[WARN] Failed to push booking confirmation to user: {e}")

    # Instant push alert to all registered admins
    try:
        booking_data = {
            "booking_no": booking_no,
            "customer_name": name,
            "phone": phone,
            "preferred_location": loc,
            "booking_date": b_date,
            "booking_time": b_time,
            "service_type": service,
            "notes": notes
        }
        alert_flex = build_appointment_alert_flex(booking_data)
        notify_all_admins(
            alert_text=f"🔔 [มีการนัดหมายใหม่!] คุณ {name} ({phone})\nสถานที่: {loc}\nวันที่: {b_date} ({b_time})\nบริการ: {service}",
            flex_message=alert_flex
        )
    except Exception as e:
        print(f"[WARN] Failed to notify admins of appointment: {e}")

    return jsonify({"status": "ok", "booking_no": booking_no})

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    error = None
    if request.method == "POST":
        ip = _client_ip()
        now = time.time()
        fails = _login_failures.get(ip)
        if fails and now - fails[1] > _LOGIN_LOCK_SECONDS:
            _login_failures.pop(ip, None)
            fails = None
        if fails and fails[0] >= _LOGIN_MAX_FAILS:
            wait_min = int((_LOGIN_LOCK_SECONDS - (now - fails[1])) // 60) + 1
            error = f"ใส่รหัสผิดหลายครั้งเกินไป กรุณารอประมาณ {wait_min} นาทีแล้วลองใหม่ครับ"
            return render_template("admin_login.html", error=error), 429

        pwd = request.form.get("password", "").strip()
        expected = os.getenv("ADMIN_PASSWORD", ADMIN_PASSWORD).strip()
        if pwd and hmac.compare_digest(pwd.encode("utf-8"), expected.encode("utf-8")):
            _login_failures.pop(ip, None)
            session.clear()
            session["admin_logged_in"] = True
            session.permanent = True
            return redirect(_safe_next_url(request.args.get("next")))
        else:
            if fails:
                fails[0] += 1
            else:
                _login_failures[ip] = [1, now]
            error = "รหัสผ่านไม่ถูกต้อง กรุณาลองใหม่อีกครั้งครับ"
    return render_template("admin_login.html", error=error)

@app.route("/admin/logout", methods=["GET"])
def admin_logout():
    session.pop("admin_logged_in", None)
    return redirect("/admin/login")

def admin_legacy():
    orders = database.get_recent_orders()
    schedules = database.get_active_schedules()
    prescriptions = database.get_all_prescriptions()
    promotions = database.get_all_promotions()
    admin_subscribers = database.get_all_admin_subscribers()
    appointments = database.get_recent_appointments()

    completed_orders = sum(1 for o in orders if "เสร็จ" in o.get("status", "") or "จัดส่ง" in o.get("status", "") or "ส่งมอบ" in o.get("status", ""))
    pending_orders = len(orders) - completed_orders
    pending_appointments = sum(1 for a in appointments if a.get("status") == "รอยืนยันนัดหมาย")

    stats = {
        "total_orders": len(orders),
        "pending_orders": pending_orders,
        "completed_orders": completed_orders,
        "total_promos": len(promotions),
        "total_rx": len(prescriptions),
        "total_schedules": len(schedules),
        "total_subscribers": len([s for s in admin_subscribers if s.get("is_active")]),
        "total_appointments": len(appointments),
        "pending_appointments": pending_appointments
    }

    return render_template(
        "admin_dashboard.html",
        orders=orders,
        schedules=schedules,
        prescriptions=prescriptions,
        promotions=promotions,
        admin_subscribers=admin_subscribers,
        appointments=appointments,
        line_users=database.get_all_line_users(),
        stats=stats
    )

@app.route("/admin/update_appointment", methods=["POST"])
@admin_required
def update_appointment_route():
    app_id = request.form.get("appointment_id")
    status = request.form.get("status", "").strip()
    if app_id and status:
        database.update_appointment_status(int(app_id), status)
    return redirect("/admin#appointments")

@app.route("/admin/delete_appointment", methods=["POST"])
@admin_required
def delete_appointment_route():
    app_id = request.form.get("appointment_id")
    if app_id:
        database.delete_appointment(int(app_id))
    return redirect("/admin#appointments")

@app.route("/admin/add_promotion", methods=["POST"])
@admin_required
def add_promotion_route():
    import time
    from werkzeug.utils import secure_filename

    title = request.form.get("title", "").strip()
    price = request.form.get("price", "").strip()
    tag = request.form.get("tag", "").strip()
    color = request.form.get("color", "#EA580C").strip()
    details = request.form.get("details", "").strip()
    sort_order_raw = request.form.get("sort_order", "0").strip()
    image_url = request.form.get("image_url", "").strip()

    try:
        sort_order = int(sort_order_raw)
    except ValueError:
        sort_order = 0

    # Handle promo image file upload
    promo_file = request.files.get("promo_image")
    if promo_file and promo_file.filename:
        ext = os.path.splitext(promo_file.filename)[1].lower()
        if ext in [".jpg", ".jpeg", ".png", ".webp"]:
            safe_base = secure_filename(os.path.splitext(promo_file.filename)[0]) or "promo"
            safe_name = f"promo_{int(time.time())}_{safe_base[:20]}{ext}"
            filepath = os.path.join(PROMOTIONS_FOLDER, safe_name)
            promo_file.save(filepath)
            image_url = f"/static/promotions/{safe_name}"

            # Automated Cloud Backup to GitHub db-storage
            cloud_path = f"uploads/promotions/{safe_name}"
            database.async_upload_file_to_cloud(filepath, cloud_path)

    if title and price:
        database.add_promotion(title, price, tag, color, details, sort_order, image_url)
    return redirect("/admin#promotions")

@app.route("/admin/delete_promotion", methods=["POST"])
@admin_required
def delete_promotion_route():
    promo_id = request.form.get("promo_id")
    if promo_id:
        database.delete_promotion(int(promo_id))
    return redirect("/admin")

@app.route("/admin/add_prescription", methods=["POST"])
@admin_required
def add_prescription_route():
    import time
    phone = request.form.get("phone", "").strip()
    customer_name = request.form.get("customer_name", "").strip()
    patient_name = request.form.get("patient_name", "").strip() or customer_name
    relation = request.form.get("relation", "เจ้าของบัญชี").strip()
    exam_date = request.form.get("exam_date", "").strip()
    sph_r = request.form.get("sph_r", "").strip()
    cyl_r = request.form.get("cyl_r", "").strip()
    axis_r = request.form.get("axis_r", "").strip()
    add_r = request.form.get("add_r", "").strip()
    sph_l = request.form.get("sph_l", "").strip()
    cyl_l = request.form.get("cyl_l", "").strip()
    axis_l = request.form.get("axis_l", "").strip()
    add_l = request.form.get("add_l", "").strip()
    pd = request.form.get("pd", "").strip()
    notes = request.form.get("notes", "").strip()
    examiner = request.form.get("examiner", "คุณเสถียร (ช่างผู้เชี่ยวชาญ)").strip()
    line_user_id = request.form.get("line_user_id", "").strip()

    # Handle image upload
    image_url = ""
    slip_file = request.files.get("slip_image")
    if slip_file and slip_file.filename:
        ext = os.path.splitext(slip_file.filename)[1].lower()
        if ext not in [".jpg", ".jpeg", ".png", ".webp", ".heic"]:
            ext = ".jpg"
        # Random part makes the link impossible to guess (slips are private medical data)
        safe_name = f"slip_{int(time.time())}_{secrets.token_urlsafe(12)}{ext}"
        filepath = os.path.join(UPLOAD_FOLDER, safe_name)
        slip_file.save(filepath)
        image_url = f"{BASE_URL}/static/prescriptions/{safe_name}"

        # Automated Cloud Backup to GitHub db-storage
        cloud_path = f"uploads/prescriptions/{safe_name}"
        database.async_upload_file_to_cloud(filepath, cloud_path)

    # Save to database
    rx_id, resolved_uid = database.add_prescription(
        line_user_id=line_user_id,
        phone=phone,
        customer_name=customer_name,
        patient_name=patient_name,
        relation=relation,
        sph_r=sph_r, cyl_r=cyl_r, axis_r=axis_r, add_r=add_r,
        sph_l=sph_l, cyl_l=cyl_l, axis_l=axis_l, add_l=add_l,
        pd=pd, image_url=image_url, notes=notes, exam_date=exam_date,
        examiner=examiner
    )

    # Build full interactive prescription card
    rx_data = {
        "id": rx_id,
        "phone": phone,
        "patient_name": patient_name,
        "customer_name": customer_name,
        "relation": relation,
        "examiner": examiner,
        "exam_date": exam_date or datetime.now().strftime("%d/%m/%Y"),
        "sph_r": sph_r, "cyl_r": cyl_r, "axis_r": axis_r, "add_r": add_r,
        "sph_l": sph_l, "cyl_l": cyl_l, "axis_l": axis_l, "add_l": add_l,
        "pd": pd,
        "notes": notes,
        "image_url": image_url
    }
    
    rx_bubble = build_prescription_bubble(rx_data, base_url=BASE_URL)
    rx_flex = FlexMessage(
        alt_text=f"👓 ผลตรวจวัดสายตา: {patient_name} ({phone})",
        contents=FlexContainer.from_json(json.dumps(rx_bubble))
    )

    # 1. ALWAYS push to ALL active admins (คุณภูเขา, คุณนก, คุณเสถียร) 100%
    try:
        admin_alert_text = f"📋 [บันทึกสลิปสายตาใหม่]\n👤 ผู้ได้รับการตรวจ: {patient_name} ({relation})"
        if customer_name and customer_name != patient_name:
            admin_alert_text += f"\n📱 ลูกค้า: {customer_name}"
        admin_alert_text += f"\n📞 เบอร์โทร: {phone}\n👨‍⚕️ ช่างตรวจ: {examiner}"
        admin_count = notify_all_admins(
            alert_text=admin_alert_text,
            flex_message=rx_flex
        )
        print(f"[SUCCESS] Pushed prescription alert to {admin_count} admins for {patient_name}")
    except Exception as e:
        print(f"[WARN] Failed to push prescription alert to admins: {e}")

    # 2. Push to customer ONLY IF they have a known, verified LINE account (never random latest user)
    if resolved_uid and not resolved_uid.startswith("Utest_"):
        try:
            messaging_api = get_messaging_api()
            greeting = f"🎉 เสถียรการแว่น ขอส่งผลตรวจวัดสายตาของ '{patient_name}' ({relation}) เรียบร้อยแล้วครับ สามารถเปิดดูข้อมูลสลิปด้านล่างนี้ได้ตลอดเวลาครับ 👓"
            messaging_api.push_message(PushMessageRequest(
                to=resolved_uid,
                messages=[TextMessage(text=greeting), rx_flex]
            ))
            print(f"[SUCCESS] Pushed prescription flex to customer LINE: {resolved_uid}")
        except Exception as e:
            print(f"[WARN] Failed to push prescription to customer: {e}")

    return redirect("/admin")

@app.route("/admin/delete_prescription", methods=["POST"])
@admin_required
def delete_prescription_route():
    rx_id = request.form.get("rx_id")
    if rx_id:
        database.delete_prescription(int(rx_id))
    return redirect("/admin")

@app.route("/admin/add_schedule", methods=["POST"])
@admin_required
def add_schedule():
    date_range = request.form.get("date_range", "").strip()
    location = request.form.get("location", "").strip()
    note = request.form.get("note", "").strip()
    if date_range and location:
        database.add_booth_schedule(date_range, location, note)
    return redirect("/admin")

@app.route("/admin/update_order", methods=["POST"])
@admin_required
def update_order():
    order_id = request.form.get("order_id")
    status = request.form.get("status", "").strip()
    tracking_no = request.form.get("tracking_no", "").strip()

    if order_id and status:
        database.update_order_status(order_id, status, tracking_no)
        conn = database.get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM orders WHERE id = ?", (order_id,))
        order = cur.fetchone()
        conn.close()

        target_user_id = ""
        if order and order["line_user_id"]:
            target_user_id = order["line_user_id"]
        # PRIVACY: if the order has no LINE account linked, do not message a random customer.

        # Send push notification to customer
        if target_user_id:
            try:
                messaging_api = get_messaging_api()
                msg_body = f"👓 เสถียรการแว่น ขอแจ้งอัปเดตสถานะแว่นตาของคุณ ({order['customer_name']}):\n\nสถานะ: {status}"
                if tracking_no:
                    msg_body += f"\n\nเลขพัสดุ Flash Express: {tracking_no}\nตรวจสอบสถานะ: https://www.flashexpress.co.th/tracking/?se={tracking_no}"
                elif "เสร็จ" in status:
                    msg_body += f"\n\nคุณลูกค้าสามารถแวะมารับแว่นที่บูทได้เลยครับ! หากหาบูทไม่เจอ โทรติดต่อ 092-393-7770 (คุณเสถียร) ได้เลยครับ ✨"
                elif "ส่งมอบ" in status:
                    msg_body += f"\n\nทางร้านกำลังเดินทางไปส่งมอบให้ถึงมือคุณลูกค้า หากใกล้ถึงแล้วจะโทรประสานงานนะครับ 🚗"

                messaging_api.push_message(PushMessageRequest(to=target_user_id, messages=[TextMessage(text=msg_body)]))
                print(f"[SUCCESS] Pushed order update to {target_user_id}")
            except Exception as e:
                print(f"[WARN] Failed to send order status push: {e}")

    return redirect("/admin")

@app.route("/admin/add_subscriber", methods=["POST"])
@admin_required
def add_subscriber_route():
    line_user_id = request.form.get("line_user_id", "").strip()
    name = request.form.get("name", "แอดมิน").strip()
    role = request.form.get("role", "ผู้ดูแลร้าน").strip()
    if line_user_id:
        database.register_admin_subscriber(line_user_id, name=name, role=role)
        # Send instant welcome message to the registered admin
        try:
            messaging_api = get_messaging_api()
            messaging_api.push_message(
                PushMessageRequest(
                    to=line_user_id,
                    messages=[TextMessage(text=f"🎉 ยินดีต้อนรับ '{name}' เข้าสู่ระบบรับแจ้งเตือนร้านเสถียรการแว่นครับ!\n\n🔔 เมื่อมีออเดอร์ใหม่ หรือมีลูกค้านัดคิวตรวจวัดสายตา ระบบจะส่งข้อความแจ้งเตือนมายัง LINE นี้ทันทีครับ 👓")]
                )
            )
        except Exception as e:
            print(f"[WARN] Could not send welcome push to new admin {line_user_id}: {e}")
    return redirect("/admin#subscribers")

@app.route("/admin/delete_subscriber", methods=["POST"])
@admin_required
def delete_subscriber_route():
    sub_id = request.form.get("subscriber_id")
    if sub_id:
        database.delete_admin_subscriber(int(sub_id))
    return redirect("/admin#subscribers")

@app.route("/admin/test_notify", methods=["POST"])
@admin_required
def test_notify_route():
    try:
        count = notify_all_admins(
            alert_text="🧪 [ทดสอบระบบแจ้งเตือนร้านเสถียรการแว่น]\nการเชื่อมต่อสมบูรณ์! เมื่อมีออเดอร์ใหม่หรือลูกค้าขอสลิป ข้อความจะเด้งเข้า LINE นี้ทันทีครับ 👓"
        )
        return jsonify({"status": "ok", "sent_count": count})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/booth-card", methods=["GET"])
def booth_card():
    return send_file(os.path.join(os.path.dirname(__file__), "booth_stand_card.html"))

@app.route("/logo-image", methods=["GET"])
def logo_image():
    return send_file(os.path.join(os.path.dirname(__file__), "logo_original.jpg"), mimetype="image/jpeg")

@app.route("/static/promotions/<path:filename>", methods=["GET"])
def serve_promotions_file(filename):
    filepath = safe_join(PROMOTIONS_FOLDER, filename)
    if not filepath:
        abort(404)
    if not os.path.exists(filepath):
        # Auto-restore missing promo image from GitHub db-storage cloud
        cloud_path = f"uploads/promotions/{filename}"
        database.restore_file_from_cloud(cloud_path, filepath)
    if os.path.exists(filepath):
        return send_file(filepath)
    # Graceful fallback to default optical promo image
    fallback_path = os.path.join(os.path.dirname(__file__), "static", "images", "bg_model_noya.jpg")
    if os.path.exists(fallback_path):
        return send_file(fallback_path)
    abort(404)

@app.route("/static/prescriptions/<path:filename>", methods=["GET"])
def serve_prescriptions_file(filename):
    filepath = safe_join(UPLOAD_FOLDER, filename)
    if not filepath:
        abort(404)
    if not os.path.exists(filepath):
        # Auto-restore missing prescription slip from GitHub db-storage cloud
        cloud_path = f"uploads/prescriptions/{filename}"
        database.restore_file_from_cloud(cloud_path, filepath)
    if os.path.exists(filepath):
        return send_file(filepath)
    abort(404)

# ==========================================
# WEBHOOK CALLBACK
# ==========================================

@app.route("/callback", methods=["POST"])
def callback():
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data(as_text=True)

    # 1. Verification ping check
    try:
        data = json.loads(body) if body else {}
        if "events" in data and len(data.get("events", [])) == 0:
            print("[INFO] Webhook Verification ping received from LINE! Returning 200 OK.")
            return "OK", 200
    except Exception as e:
        print(f"[WARN] Error decoding JSON: {e}")

    # 2. Standard LINE Handler
    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        # SECURITY: a request without a valid LINE signature did not come from LINE.
        # Previously these were still processed, so anyone on the internet could fake
        # customer messages. If real messages ever show this warning in the Render logs,
        # LINE_CHANNEL_SECRET in Render is wrong - fix it there.
        print("[WARN] Rejected webhook with invalid LINE signature (check LINE_CHANNEL_SECRET if this repeats).")
        abort(400)
    except Exception as e:
        print(f"[ERROR] General exception: {e}")

    return "OK", 200

# ==========================================================
# v2: order tracking, chat inbox, promotions, new dashboard
# ==========================================================
import io
from urllib.parse import quote as _urlquote
import address_parser

SHOP_PHONE_NOK = "0854336699"
SHOP_PHONE_SATHIEN = "0923937770"
BRAND_INK = "#1B2740"
BRAND_COAT = "#1E6B7A"
BRAND_MUTED = "#6B7280"
TH_MONTHS = ["", "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]


def th_date(value):
    """'2026-12-03' or '2026-12-03 10:00:00' -> '3 ธ.ค.'"""
    if not value:
        return ""
    try:
        d = datetime.strptime(str(value)[:10], "%Y-%m-%d")
        return f"{d.day} {TH_MONTHS[d.month]}"
    except Exception:
        return str(value)


_TITLE_RE = re.compile(r"^(?:(?:คุณ|นางสาว|น\.ส\.|นส\.|ด\.ช\.|ด\.ญ\.)\s*|(?:นาย|นาง)\s+)")

def strip_title(name):
    """'นาย ปรเมศวร์ มาถึง' -> 'ปรเมศวร์ มาถึง' (so we never print 'คุณนาย ...')"""
    return _TITLE_RE.sub("", (name or "").strip()).strip()


def stage_names(delivery):
    if delivery == "pickup":
        return {1: "กำลังทำแว่น", 2: "พร้อมรับแว่น", 3: "รับแว่นแล้ว"}
    return {1: "กำลังทำแว่น", 2: "แว่นเสร็จแล้ว", 3: "จัดส่งแล้ว"}


def flash_url(tracking_no):
    return f"https://www.flashexpress.co.th/tracking/?se={_urlquote(tracking_no)}"


def _stage_context(stage, delivery, order):
    if stage == 1:
        due = order.get("due_date")
        return ("ช่างกำลังประกอบแว่นให้", f"คาดว่าเสร็จ {th_date(due)}" if due else "")
    if stage == 2:
        return ("กำลังแพ็กเตรียมส่ง Flash", "") if delivery == "ship" \
            else ("มารับได้ที่ร้านหรือบูทเลย", "")
    if delivery == "ship":
        return ("รอรับพัสดุภายใน 1-3 วัน", "")
    return ("รับแว่นเรียบร้อย", "ขอบคุณที่ใช้บริการเสถียรการแว่น")


def build_order_bubble(order):
    stage = database.order_stage(order.get("status"))
    delivery = order.get("delivery") or ("pickup" if not (order.get("address") or "").strip() else "ship")
    names = stage_names(delivery)
    first_name = (strip_title(order.get("customer_name")) or "ลูกค้า").split()[0]
    line1, line2 = _stage_context(stage, delivery, order)
    updated = th_date(order.get("updated_at") or order.get("created_at"))

    # progress bar: 3 rounded segments + labels
    bars, labels = [], []
    for n in (1, 2, 3):
        done = n <= stage
        bars.append({"type": "box", "layout": "vertical", "flex": 1, "height": "6px", "cornerRadius": "3px",
                     "backgroundColor": BRAND_COAT if done else "#E3E7ED", "contents": []})
        labels.append({"type": "text", "text": names[n], "flex": 1, "size": "xxs", "align": "center",
                       "weight": "bold" if n == stage else "regular",
                       "color": BRAND_INK if done else "#9AA1AC", "wrap": True})

    def info(label, value):
        return {"type": "box", "layout": "horizontal", "margin": "md", "contents": [
            {"type": "text", "text": label, "size": "sm", "color": BRAND_MUTED, "flex": 4},
            {"type": "text", "text": value, "size": "sm", "color": BRAND_INK, "weight": "bold", "flex": 6,
             "align": "end", "wrap": True}]}

    rows = [info("รับแว่นแบบ", "ส่ง Flash Express" if delivery == "ship" else "รับที่ร้าน / บูท"),
            info("เลขออเดอร์", order.get("order_no", ""))]
    if order.get("tracking_no"):
        rows.append(info("เลขพัสดุ", order["tracking_no"]))
    rows.append(info("อัปเดตล่าสุด", updated or "-"))

    footer = []
    if delivery == "ship" and stage == 3 and order.get("tracking_no"):
        footer.append({"type": "button", "style": "primary", "color": BRAND_COAT, "height": "md",
                       "action": {"type": "uri", "label": "ติดตามพัสดุ Flash", "uri": flash_url(order["tracking_no"])}})
    elif delivery == "pickup" and stage == 2:
        footer.append({"type": "button", "style": "primary", "color": BRAND_COAT, "height": "md",
                       "action": {"type": "message", "label": "ดูบูทสัปดาห์นี้", "text": "พิกัดบูทสัปดาห์นี้"}})
    footer.append({"type": "button", "style": "link", "height": "sm", "color": BRAND_INK,
                   "action": {"type": "uri", "label": "โทรหาร้าน", "uri": f"tel:{SHOP_PHONE_NOK}"}})

    return {
        "type": "bubble", "size": "mega",
        "header": {
            "type": "box", "layout": "vertical", "paddingAll": "20px", "paddingBottom": "22px",
            "background": {"type": "linearGradient", "angle": "135deg", "startColor": BRAND_INK, "endColor": "#24506A"},
            "contents": [
                {"type": "box", "layout": "horizontal", "contents": [
                    {"type": "text", "text": f"แว่นของคุณ{first_name}", "size": "sm", "color": "#D7E0EC", "flex": 1, "weight": "bold"},
                    {"type": "text", "text": "เสถียรการแว่น", "size": "xxs", "color": "#8FA3BD", "align": "end", "gravity": "center"}]},
                {"type": "text", "text": names[stage], "size": "xxl", "weight": "bold", "color": "#FFFFFF", "margin": "lg"},
                {"type": "text", "text": line1, "size": "sm", "color": "#D7E0EC", "wrap": True, "margin": "xs"},
                *([{"type": "text", "text": line2, "size": "sm", "color": "#9FD3DC", "weight": "bold", "wrap": True, "margin": "md"}] if line2 else [])
            ]},
        "body": {
            "type": "box", "layout": "vertical", "paddingAll": "20px", "contents": [
                {"type": "box", "layout": "horizontal", "spacing": "xs", "contents": bars},
                {"type": "box", "layout": "horizontal", "spacing": "xs", "margin": "sm", "contents": labels},
                {"type": "separator", "margin": "xl", "color": "#EEF0F3"},
                *rows
            ]},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingTop": "0px", "contents": footer},
        "styles": {"footer": {"separator": False}}
    }


def build_orders_flex(orders):
    bubbles = [build_order_bubble(o) for o in orders[:5]]
    contents = bubbles[0] if len(bubbles) == 1 else {"type": "carousel", "contents": bubbles}
    return FlexMessage(alt_text="สถานะแว่นของคุณ - เสถียรการแว่น",
                       contents=FlexContainer.from_json(json.dumps(contents)))


def get_tracking_reply(user_id, query=""):
    if query:
        found = database.find_orders_by_phone_or_no(query)
        if not found:
            return TextMessage(text=(
                "ยังไม่พบแว่นจากข้อมูลนี้ครับ ลองตรวจเลขอีกครั้ง\n"
                "หรือทักแชทนี้ได้เลย คุณเสถียร / คุณนกจะช่วยเช็กให้ครับ"))
        if user_id:
            database.bind_orders_to_user([o["id"] for o in found], user_id)
        return build_orders_flex(found)

    orders = database.get_orders_by_user(user_id) if user_id else []
    if not orders:
        return TextMessage(text=(
            "ยังไม่พบแว่นที่ผูกกับ LINE นี้ครับ\n\n"
            "พิมพ์คำว่า สถานะ ตามด้วยเบอร์โทรที่ให้ร้านไว้ได้เลย\n"
            "เช่น  สถานะ 0812345678"))
    recent = [o for o in orders if database.order_stage(o.get("status")) < 3] or orders[:1]
    return build_orders_flex(recent)


def notify_customer_stage(order_id):
    """One push per order, only at the moment the customer actually needs it:
    'ready' for pickup orders, 'shipped' for delivery orders."""
    order = database.get_order(order_id)
    if not order or not order.get("line_user_id") or not order.get("notify_customer"):
        return False
    stage = database.order_stage(order.get("status"))
    target = 2 if order.get("delivery") == "pickup" else 3
    if stage < target or (order.get("notified_stage") or 0) >= target:
        return False
    try:
        get_messaging_api().push_message(PushMessageRequest(
            to=order["line_user_id"], messages=[build_orders_flex([order])]))
        database.update_order_fields(order_id, notified_stage=target)
        print(f"[SUCCESS] Notified customer of order {order['order_no']} stage {target}")
        return True
    except Exception as e:
        print(f"[WARN] Customer notify failed for {order.get('order_no')}: {e}")
        return False


_profile_checked = {}

def capture_inbox(user_id, msg_type, text="", line_message_id=""):
    if not user_id or (text and text.startswith("#")):
        return
    try:
        database.add_inbox_message(user_id, msg_type, text, line_message_id)
        last = _profile_checked.get(user_id, 0)
        known = database.get_line_user(user_id) or {}
        if time.time() - last > 6 * 3600 or not known.get("display_name"):
            _profile_checked[user_id] = time.time()
            prof = get_messaging_api().get_profile(user_id)  # free API call, not a message
            database.update_line_user_profile(user_id, prof.display_name or "", prof.picture_url or "")
    except Exception as e:
        print(f"[WARN] Inbox capture: {e}")


# Bright "pop" versions of each promo colour, readable on top of a photo
PROMO_POP = {"#1E6B7A": "#5EEAD4", "#1B2740": "#93C5FD", "#7A4E2D": "#FDBA74",
             "#B42318": "#FCA5A5", "#2F7D4F": "#86EFAC", "#B45309": "#FDE68A"}


def _promo_price(p):
    price = (p.get("price") or "").strip()
    if not price:
        return ""
    return price if any(ch in price for ch in "฿บาท") else f"฿{price.rstrip('-')}"


def _promo_gallery_strip(p, images):
    """Row of up to 3 square product photos; tapping opens the full gallery page."""
    if not images:
        return None
    link = f"{BASE_URL}/p/{p['id']}" if p.get("id") else BASE_URL
    shown = images[:3]
    extra = len(images) - 3
    cells = []
    for i, im in enumerate(shown):
        url = f"{BASE_URL}{im['image_url']}" if im["image_url"].startswith("/") else im["image_url"]
        inner = [{"type": "image", "url": url, "size": "full", "aspectRatio": "1:1", "aspectMode": "cover",
                  "action": {"type": "uri", "label": "ดูรูป", "uri": link}}]
        if i == 2 and extra > 0:
            inner.append({"type": "box", "layout": "vertical", "position": "absolute", "offsetTop": "0px",
                          "offsetBottom": "0px", "offsetStart": "0px", "offsetEnd": "0px",
                          "backgroundColor": "#00000080", "justifyContent": "center", "alignItems": "center",
                          "contents": [{"type": "text", "text": f"+{extra}", "size": "xl", "weight": "bold", "color": "#FFFFFF"}]})
        cell = {"type": "box", "layout": "vertical", "flex": 1, "contents": [
            {"type": "box", "layout": "vertical", "cornerRadius": "10px", "contents": inner}]}
        cap = (im.get("caption") or "").strip()
        if cap:
            cell["contents"].append({"type": "text", "text": cap, "size": "xxs", "color": BRAND_MUTED,
                                     "margin": "xs", "maxLines": 1, "align": "center"})
        cells.append(cell)
    while len(cells) < 3:
        cells.append({"type": "box", "layout": "vertical", "flex": 1, "contents": []})
    return {"type": "box", "layout": "vertical", "paddingStart": "16px", "paddingEnd": "16px", "paddingTop": "14px",
            "contents": [
                {"type": "box", "layout": "horizontal", "contents": [
                    {"type": "text", "text": "ตัวอย่างสินค้า", "size": "xs", "weight": "bold", "color": BRAND_INK, "flex": 1},
                    {"type": "text", "text": f"ดูทั้งหมด {len(images)} รูป ›", "size": "xs", "color": BRAND_COAT,
                     "align": "end", "action": {"type": "uri", "label": "ดูทั้งหมด", "uri": link}}]},
                {"type": "box", "layout": "horizontal", "spacing": "sm", "margin": "sm", "contents": cells}]}


def build_promo_bubble(p, images=None):
    accent = p.get("color") if re.fullmatch(r"#[0-9A-Fa-f]{6}", p.get("color") or "") else BRAND_COAT
    pop = PROMO_POP.get(accent.upper(), "#FDE68A")
    title = (p.get("title") or "โปรโมชั่น").strip()
    tag = (p.get("tag") or "").strip() or "🔥 โปรเด็ด"
    price = _promo_price(p)
    img = p.get("image_url")
    img_url = (f"{BASE_URL}{img}" if img.startswith("/") else img) if img else ""

    pill = lambda text, bg, color="#FFFFFF": {
        "type": "box", "layout": "vertical", "backgroundColor": bg, "cornerRadius": "20px",
        "paddingTop": "5px", "paddingBottom": "5px", "paddingStart": "12px", "paddingEnd": "12px",
        "contents": [{"type": "text", "text": text, "size": "xs", "weight": "bold", "color": color}]}

    headline = [
        {"type": "text", "text": title, "size": "xxl", "weight": "bold", "color": "#FFFFFF", "wrap": True, "maxLines": 3},
        *([{"type": "text", "text": price, "size": "3xl", "weight": "bold", "color": pop, "margin": "sm"}] if price else []),
    ]
    top_row = {"type": "box", "layout": "horizontal", "contents": [
        {"type": "box", "layout": "vertical", "flex": 0, "contents": [pill(tag, accent if img_url else "#FFFFFF33")]},
        {"type": "box", "layout": "vertical", "flex": 1, "contents": []},
        *([{"type": "box", "layout": "vertical", "flex": 0, "contents": [pill(f"⏳ ถึง {th_date(p['expires_on'])}", "#000000B3")]}]
          if p.get("expires_on") else [])]}

    if img_url:
        hero = {"type": "box", "layout": "vertical", "paddingAll": "0px", "contents": [
            {"type": "image", "url": img_url, "size": "full", "aspectRatio": "4:5", "aspectMode": "cover", "gravity": "top"},
            {"type": "box", "layout": "vertical", "position": "absolute", "offsetTop": "14px",
             "offsetStart": "14px", "offsetEnd": "14px", "contents": [top_row]},
            {"type": "box", "layout": "vertical", "position": "absolute", "offsetBottom": "0px",
             "offsetStart": "0px", "offsetEnd": "0px", "paddingAll": "18px", "paddingTop": "64px",
             "background": {"type": "linearGradient", "angle": "0deg", "startColor": "#000000E6",
                            "centerColor": "#00000080", "endColor": "#00000000"},
             "contents": headline}]}
    else:
        hero = {"type": "box", "layout": "vertical", "paddingAll": "18px", "paddingBottom": "24px",
                "background": {"type": "linearGradient", "angle": "135deg", "startColor": accent, "endColor": BRAND_INK},
                "contents": [top_row, {"type": "box", "layout": "vertical", "margin": "xxl", "contents": headline}]}

    lines = [l.strip() for l in (p.get("details") or "").split("\n") if l.strip()][:6]
    details = [{"type": "box", "layout": "horizontal", "spacing": "sm", "margin": "sm" if i else "none", "contents": [
        {"type": "text", "text": "✦", "size": "sm", "color": accent, "flex": 0, "weight": "bold"},
        {"type": "text", "text": l, "size": "sm", "color": "#334155", "wrap": True, "flex": 1}]} for i, l in enumerate(lines)]

    body = [hero]
    strip = _promo_gallery_strip(p, images or [])
    if strip:
        body.append(strip)
    if details:
        body.append({"type": "box", "layout": "vertical", "paddingAll": "16px", "paddingBottom": "4px", "contents": details})

    return {
        "type": "bubble", "size": "mega",
        "body": {"type": "box", "layout": "vertical", "paddingAll": "0px", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingAll": "16px", "contents": [
            {"type": "button", "style": "primary", "color": accent, "height": "md",
             "action": {"type": "message", "label": "💬 สนใจโปรนี้", "text": f"{PROMO_INTEREST_PREFIX} {title}"[:300]}},
            {"type": "button", "style": "link", "height": "sm", "color": BRAND_INK,
             "action": {"type": "uri", "label": "📞 โทรหาร้าน", "uri": f"tel:{SHOP_PHONE_NOK}"}}]},
        "styles": {"footer": {"separator": False}}
    }


def build_promotion_carousel(promos):
    if not promos:
        return TextMessage(text=(
            "ตอนนี้ร้านยังไม่มีโปรโมชั่นพิเศษครับ\n"
            "ทักแชทสอบถามคุณเสถียร / คุณนกได้เลย ยินดีให้คำปรึกษาครับ 👓"))
    promos = promos[:10]
    imgs = database.get_promo_images_map([p["id"] for p in promos if p.get("id")])
    bubbles = [build_promo_bubble(p, imgs.get(p.get("id"), [])) for p in promos]
    contents = bubbles[0] if len(bubbles) == 1 else {"type": "carousel", "contents": bubbles}
    return FlexMessage(alt_text="โปรโมชั่น เสถียรการแว่น 🔥", contents=FlexContainer.from_json(json.dumps(contents)))


# ---------------------------- Dashboard API ----------------------------
def _api_guard():
    # Same-origin fetch from the dashboard only (simple CSRF protection)
    if request.headers.get("X-Requested-With") != "fetch":
        abort(403)


def _order_view(o):
    stage = database.order_stage(o.get("status"))
    delivery = o.get("delivery") or "ship"
    return {
        "id": o["id"], "order_no": o.get("order_no"), "customer_name": o.get("customer_name") or "",
        "phone": o.get("phone") or "", "address": o.get("address") or "", "details": o.get("order_details") or "",
        "status": o.get("status") or "", "stage": stage, "stage_name": stage_names(delivery)[stage],
        "delivery": delivery, "due_date": o.get("due_date") or "", "tracking_no": o.get("tracking_no") or "",
        "notify": bool(o.get("notify_customer", 1)), "linked": bool(o.get("line_user_id")),
        "created_at": o.get("created_at") or "", "updated_at": o.get("updated_at") or "",
    }


def _promo_view(p, images=None):
    if images is None:
        images = database.get_promo_images(p["id"])
    return {k: p.get(k) for k in ("id", "title", "price", "tag", "details", "color", "image_url", "expires_on", "sort_order")} | {
        "is_active": bool(p.get("is_active")),
        "images": [{"id": i["id"], "image_url": i["image_url"], "caption": i.get("caption") or ""} for i in images]}


PROMO_INTEREST_PREFIX = "สนใจโปร:"

def is_button_text(text):
    """Texts our own cards/menus send on the customer's behalf (never a name or address)."""
    t = (text or "").strip()
    return t.startswith(PROMO_INTEREST_PREFIX) or t.startswith("สนใจ") and len(t) < 60 and "ครับ" in t[-5:] \
        or t.replace(" ", "") in {"ติดตามแว่น/พัสดุ", "โปรโมชั่น", "พิกัดบูทสัปดาห์นี้", "บริการหลังการขาย", "โทรติดต่อร้าน"}


def _inbox_view():
    threads = database.get_inbox_threads()
    for t in threads:
        texts, interests = [], []
        for m in t["messages"]:
            if m["type"] != "text" or not m["text"]:
                continue
            if is_button_text(m["text"]):
                m["kind"] = "button"            # sent by a card button, not typed by the customer
                if m["text"].startswith(PROMO_INTEREST_PREFIX):
                    interests.append(m["text"][len(PROMO_INTEREST_PREFIX):].strip())
            else:
                texts.append(m["text"])
        sug = address_parser.parse(texts) if texts else {"name": "", "phone": "", "address": "", "postcode": "", "missing": []}
        known = re.sub(r"\D", "", t.get("known_phone") or "")
        if not sug.get("phone") and address_parser.valid_phone(known):
            sug["phone"] = known
            sug["missing"] = [x for x in sug.get("missing", []) if x != "เบอร์โทร"]
        t["interests"] = interests
        t["has_typed_text"] = bool(texts)
        t["suggestion"] = sug
        t["has_image"] = any(m["type"] == "image" for m in t["messages"])
    return threads


@app.route("/admin", methods=["GET"])
@admin_required
def admin():
    return render_template("admin_app.html")


@app.route("/admin/classic", methods=["GET"])
@admin_required
def admin_classic():
    return admin_legacy()


def _all_promo_views():
    promos = database.get_all_promotions()
    imgs = database.get_promo_images_map([p["id"] for p in promos])
    return [_promo_view(p, imgs.get(p["id"], [])) for p in promos]


@app.route("/admin/api/state", methods=["GET"])
@admin_required
def admin_api_state():
    _api_guard()
    return jsonify({
        "orders": [_order_view(o) for o in database.get_orders_for_board()],
        "inbox": _inbox_view(),
        "promotions": _all_promo_views(),
        "schedules": database.get_all_schedules(),
        "today": datetime.now().strftime("%Y-%m-%d"),
    })


@app.route("/admin/api/orders", methods=["POST"])
@admin_required
def admin_api_create_order():
    _api_guard()
    d = request.get_json(force=True) or {}
    name = (d.get("customer_name") or "").strip()
    phone = re.sub(r"\D", "", d.get("phone") or "")
    if not name:
        return jsonify({"ok": False, "error": "กรุณาใส่ชื่อลูกค้า"}), 400
    delivery = "pickup" if d.get("delivery") == "pickup" else "ship"
    if delivery == "ship" and len((d.get("address") or "").strip()) < 10:
        return jsonify({"ok": False, "error": "กรุณาใส่ที่อยู่จัดส่ง หรือเลือก 'รับที่ร้าน/บูท'"}), 400
    order_id, order_no = database.create_order_v2(
        (d.get("line_user_id") or "").strip(), name, phone, (d.get("address") or "").strip(),
        (d.get("details") or "").strip(), delivery, (d.get("due_date") or "").strip(),
        1 if d.get("notify", True) else 0, d.get("inbox_ids") or [])
    return jsonify({"ok": True, "order": _order_view(database.get_order(order_id))})


@app.route("/admin/api/orders/<int:order_id>", methods=["POST"])
@admin_required
def admin_api_update_order(order_id):
    _api_guard()
    order = database.get_order(order_id)
    if not order:
        return jsonify({"ok": False, "error": "ไม่พบออเดอร์"}), 404
    d = request.get_json(force=True) or {}
    fields = {}
    for k_in, k_db in (("customer_name", "customer_name"), ("address", "address"), ("details", "order_details"),
                       ("due_date", "due_date"), ("tracking_no", "tracking_no")):
        if k_in in d:
            fields[k_db] = (d[k_in] or "").strip()
    if "phone" in d:
        fields["phone"] = re.sub(r"\D", "", d["phone"] or "")
    if "delivery" in d:
        fields["delivery"] = "pickup" if d["delivery"] == "pickup" else "ship"
    if "notify" in d:
        fields["notify_customer"] = 1 if d["notify"] else 0
    if "stage" in d:
        stage = max(1, min(3, int(d["stage"])))
        delivery = fields.get("delivery") or order.get("delivery") or "ship"
        fields["status"] = stage_names(delivery)[stage]
    database.update_order_fields(order_id, **fields)
    notified = notify_customer_stage(order_id) if "stage" in d else False
    return jsonify({"ok": True, "notified": notified, "order": _order_view(database.get_order(order_id))})


@app.route("/admin/api/inbox/<user_id>/dismiss", methods=["POST"])
@admin_required
def admin_api_dismiss_inbox(user_id):
    _api_guard()
    database.dismiss_inbox_user(user_id)
    return jsonify({"ok": True})


@app.route("/admin/inbox_image/<message_id>", methods=["GET"])
@admin_required
def admin_inbox_image(message_id):
    if not re.fullmatch(r"\d{1,30}", message_id):
        abort(404)
    cache_path = os.path.join("/tmp", f"line_img_{message_id}.jpg")
    if not os.path.exists(cache_path):
        try:
            token = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", CHANNEL_ACCESS_TOKEN).strip()
            blob = MessagingApiBlob(ApiClient(Configuration(access_token=token)))
            data = blob.get_message_content(message_id)
            with open(cache_path, "wb") as f:
                f.write(data)
        except Exception as e:
            print(f"[WARN] Could not load LINE image {message_id}: {e}")
            abort(404)
    resp = send_file(cache_path, mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp


ALLOWED_PROMO_EXT = {".jpg", ".jpeg", ".png", ".webp"}

@app.route("/admin/api/promotions", methods=["POST"])
@admin_required
def admin_api_save_promotion():
    _api_guard()
    f = request.form
    promo_id = int(f.get("id") or 0) or None
    title = (f.get("title") or "").strip()
    if not title:
        return jsonify({"ok": False, "error": "กรุณาใส่ชื่อโปรโมชั่น"}), 400
    existing = database.get_promotion(promo_id) if promo_id else None
    image_url = (existing or {}).get("image_url") or ""
    if f.get("remove_image") == "1":
        image_url = ""
    upload = request.files.get("image")
    if upload and upload.filename:
        image_url, err = _save_promo_upload(upload, "promo")
        if err:
            return jsonify({"ok": False, "error": err}), 400
    color = f.get("color") or BRAND_COAT
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
        color = BRAND_COAT
    pid = database.save_promotion(promo_id, title, (f.get("price") or "").strip(), (f.get("tag") or "").strip(),
                                  (f.get("details") or "").strip(), color, image_url,
                                  (f.get("expires_on") or "").strip(), 1 if f.get("is_active", "1") == "1" else 0)
    return jsonify({"ok": True, "promotion": _promo_view(database.get_promotion(pid))})


def _save_promo_upload(upload, prefix="promo"):
    """Validate and store an uploaded promo photo; returns (url, error)."""
    ext = os.path.splitext(upload.filename or "")[1].lower() or ".jpg"
    if ext not in ALLOWED_PROMO_EXT:
        return None, "รองรับเฉพาะรูป JPG / PNG / WEBP"
    data = upload.read()
    if len(data) > 8 * 1024 * 1024:
        return None, "รูปใหญ่เกิน 8 MB"
    safe_name = f"{prefix}_{int(time.time())}_{secrets.token_hex(4)}{ext}"
    filepath = os.path.join(PROMOTIONS_FOLDER, safe_name)
    with open(filepath, "wb") as out:
        out.write(data)
    database.async_upload_file_to_cloud(filepath, f"uploads/promotions/{safe_name}")
    return f"/static/promotions/{safe_name}", None


@app.route("/admin/api/promotions/<int:promo_id>/images", methods=["POST"])
@admin_required
def admin_api_promo_add_image(promo_id):
    _api_guard()
    if not database.get_promotion(promo_id):
        return jsonify({"ok": False, "error": "ไม่พบโปรโมชั่น"}), 404
    upload = request.files.get("image")
    if not upload:
        return jsonify({"ok": False, "error": "ไม่พบรูป"}), 400
    url, err = _save_promo_upload(upload, "item")
    if err:
        return jsonify({"ok": False, "error": err}), 400
    img_id = database.add_promo_image(promo_id, url, (request.form.get("caption") or "").strip()[:40])
    if not img_id:
        return jsonify({"ok": False, "error": f"ใส่รูปได้สูงสุด {database.PROMO_IMAGES_MAX} รูปต่อโปร"}), 400
    return jsonify({"ok": True, "promotion": _promo_view(database.get_promotion(promo_id))})


@app.route("/admin/api/promo_images/<int:img_id>", methods=["POST"])
@admin_required
def admin_api_promo_image_caption(img_id):
    _api_guard()
    database.update_promo_image_caption(img_id, ((request.get_json(force=True) or {}).get("caption") or "").strip()[:40])
    return jsonify({"ok": True})


@app.route("/admin/api/promo_images/<int:img_id>/delete", methods=["POST"])
@admin_required
def admin_api_promo_image_delete(img_id):
    _api_guard()
    database.delete_promo_image(img_id)
    return jsonify({"ok": True})


@app.route("/p/<int:promo_id>", methods=["GET"])
def promo_gallery(promo_id):
    p = database.get_promotion(promo_id)
    today = datetime.now().strftime("%Y-%m-%d")
    if not p or not p.get("is_active") or (p.get("expires_on") and p["expires_on"] < today):
        return render_template("promo_gallery.html", promo=None), 404
    basic_id = get_bot_basic_id()
    chat_link = f"https://line.me/R/oaMessage/{basic_id}/?{_urlquote(PROMO_INTEREST_PREFIX + ' ' + p['title'])}" if basic_id else ""
    accent = p.get("color") if re.fullmatch(r"#[0-9A-Fa-f]{6}", p.get("color") or "") else BRAND_COAT
    return render_template("promo_gallery.html", promo=p, images=database.get_promo_images(promo_id),
                           price=_promo_price(p), accent=accent, pop=PROMO_POP.get(accent.upper(), "#FDE68A"),
                           details=[l.strip() for l in (p.get("details") or "").split("\n") if l.strip()],
                           expires=th_date(p.get("expires_on")), chat_link=chat_link)


@app.route("/admin/api/promotions/<int:promo_id>/active", methods=["POST"])
@admin_required
def admin_api_promo_active(promo_id):
    _api_guard()
    database.set_promotion_active(promo_id, bool((request.get_json(force=True) or {}).get("active")))
    return jsonify({"ok": True})


@app.route("/admin/api/promotions/order", methods=["POST"])
@admin_required
def admin_api_promo_order():
    _api_guard()
    ids = (request.get_json(force=True) or {}).get("ids") or []
    database.reorder_promotions([int(i) for i in ids])
    return jsonify({"ok": True})


@app.route("/admin/api/promotions/<int:promo_id>/delete", methods=["POST"])
@admin_required
def admin_api_promo_delete(promo_id):
    _api_guard()
    database.delete_promotion(promo_id)
    return jsonify({"ok": True})


@app.route("/admin/api/booth", methods=["POST"])
@admin_required
def admin_api_booth():
    _api_guard()
    d = request.get_json(force=True) or {}
    date_range, location = (d.get("date_range") or "").strip(), (d.get("location") or "").strip()
    if d.get("id") and "is_active" in d and not location:
        sched = next((s for s in database.get_all_schedules() if s["id"] == int(d["id"])), None)
        if sched:
            database.save_booth_schedule(sched["id"], sched["date_range"], sched["location"], sched.get("note") or "",
                                         1 if d["is_active"] else 0)
        return jsonify({"ok": True, "schedules": database.get_all_schedules()})
    if not date_range or not location:
        return jsonify({"ok": False, "error": "กรุณาใส่ช่วงวันและสถานที่"}), 400
    database.save_booth_schedule(int(d.get("id") or 0) or None, date_range, location, (d.get("note") or "").strip(),
                                 1 if d.get("is_active", True) else 0)
    return jsonify({"ok": True, "schedules": database.get_all_schedules()})


_bot_basic_id = {"value": os.getenv("LINE_BASIC_ID", "").strip()}

def get_bot_basic_id():
    if not _bot_basic_id["value"]:
        try:
            _bot_basic_id["value"] = get_messaging_api().get_bot_info().basic_id or ""
        except Exception as e:
            print(f"[WARN] Could not read LINE basic ID: {e}")
    return _bot_basic_id["value"]


@app.route("/admin/order/<int:order_id>/card", methods=["GET"])
@admin_required
def admin_order_card(order_id):
    import qrcode
    import qrcode.image.svg
    order = database.get_order(order_id)
    if not order:
        abort(404)
    basic_id = get_bot_basic_id()
    text = f"สถานะ {order['order_no']}"
    link = f"https://line.me/R/oaMessage/{basic_id}/?{_urlquote(text)}" if basic_id else ""
    svg = ""
    if link:
        img = qrcode.make(link, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=1)
        buf = io.BytesIO()
        img.save(buf)
        svg = buf.getvalue().decode("utf-8")
        svg = svg[svg.find("<svg"):]
    view = _order_view(order)
    view["display_name"] = strip_title(view["customer_name"]) or view["customer_name"]
    return render_template("order_card.html", order=view, qr_svg=svg, link=link,
                           due=th_date(view["due_date"]), check_text=text)




# ---------- unified card style for menu destinations (v3) ----------
def _brand_header(kicker, title, subtitle=""):
    return {"type": "box", "layout": "vertical", "paddingAll": "20px",
            "background": {"type": "linearGradient", "angle": "135deg", "startColor": BRAND_INK, "endColor": "#24506A"},
            "contents": [
                {"type": "text", "text": kicker, "size": "xs", "color": "#9FD3DC", "weight": "bold"},
                {"type": "text", "text": title, "size": "xxl", "weight": "bold", "color": "#FFFFFF", "margin": "sm", "wrap": True},
                *([{"type": "text", "text": subtitle, "size": "sm", "color": "#D7E0EC", "wrap": True, "margin": "xs"}] if subtitle else [])]}


def _call_buttons():
    return [
        {"type": "button", "style": "primary", "color": BRAND_COAT, "height": "md",
         "action": {"type": "uri", "label": "โทรหาคุณนก", "uri": f"tel:{SHOP_PHONE_NOK}"}},
        {"type": "button", "style": "secondary", "height": "md",
         "action": {"type": "uri", "label": "โทรหาคุณเสถียร", "uri": f"tel:{SHOP_PHONE_SATHIEN}"}}]


def _bubble(header, body_contents, footer_contents):
    return {"type": "bubble", "size": "mega", "header": header,
            "body": {"type": "box", "layout": "vertical", "paddingAll": "20px", "contents": body_contents},
            "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingTop": "0px", "contents": footer_contents}}


def _flex(alt, bubble):
    return FlexMessage(alt_text=alt, contents=FlexContainer.from_json(json.dumps(bubble)))


def _point(text, sub=""):
    return {"type": "box", "layout": "horizontal", "spacing": "md", "margin": "lg", "contents": [
        {"type": "box", "layout": "vertical", "width": "8px", "height": "8px", "cornerRadius": "4px",
         "backgroundColor": BRAND_COAT, "offsetTop": "7px", "contents": []},
        {"type": "box", "layout": "vertical", "flex": 1, "contents": [
            {"type": "text", "text": text, "size": "md", "weight": "bold", "color": BRAND_INK, "wrap": True},
            *([{"type": "text", "text": sub, "size": "sm", "color": BRAND_MUTED, "wrap": True}] if sub else [])]}]}


def get_booth_location_flex():
    schedules = database.get_active_schedules()
    body = []
    if schedules:
        for i, s in enumerate(schedules[:5]):
            body.append({"type": "box", "layout": "vertical", "paddingAll": "14px", "cornerRadius": "12px",
                         "backgroundColor": "#EEF6F7" if i == 0 else "#F4F5F7", "margin": "none" if i == 0 else "md",
                         "contents": [
                             {"type": "text", "text": s["date_range"], "size": "xs", "weight": "bold", "color": BRAND_COAT},
                             {"type": "text", "text": s["location"], "size": "md", "weight": "bold", "color": BRAND_INK, "wrap": True, "margin": "xs"},
                             *([{"type": "text", "text": s["note"], "size": "sm", "color": BRAND_MUTED, "wrap": True, "margin": "xs"}] if s.get("note") else [])]})
    else:
        body.append({"type": "text", "text": "ช่วงนี้คุณพ่อประจำอยู่ที่ร้านหลัก ศูนย์ราชการ แจ้งวัฒนะ อาคาร B ชั้น 1 (ตรงข้าม AIS)",
                     "size": "md", "color": BRAND_INK, "wrap": True})
    body.append({"type": "text", "text": "ก่อนไป โทรเช็กพิกัดหน้างานได้เลย", "size": "sm", "color": BRAND_MUTED, "margin": "lg", "wrap": True})
    bubble = _bubble(_brand_header("เสถียรการแว่น สัญจร", "บูทสัปดาห์นี้", "ตรวจวัดสายตาและตัดแว่นนอกสถานที่"), body,
                     [{"type": "button", "style": "primary", "color": BRAND_COAT, "height": "md",
                       "action": {"type": "uri", "label": "โทรหาคุณเสถียร", "uri": f"tel:{SHOP_PHONE_SATHIEN}"}}])
    return _flex("บูทสัปดาห์นี้ - เสถียรการแว่น", bubble)


def get_service_care_flex():
    body = [
        {"type": "text", "text": "แว่นจากร้านเรา ดูแลให้ฟรีตลอดการใช้งาน", "size": "md", "color": BRAND_INK, "wrap": True},
        _point("ดัดทรงให้กระชับหน้า", "แว่นหลวม ไหล หรือเบี้ยว"),
        _point("เปลี่ยนแป้นจมูก ขันน็อต", "แป้นหลุด เหลือง หรือน็อตหลวม"),
        _point("ล้างทำความสะอาด", "ด้วยน้ำยาสำหรับเลนส์โดยเฉพาะ"),
        {"type": "text", "text": "แวะมาที่ร้านหรือบูทได้เลย หรือโทรถามก่อนก็ได้", "size": "sm", "color": BRAND_MUTED, "wrap": True, "margin": "xl"}]
    bubble = _bubble(_brand_header("บริการหลังการขาย", "ดูแลแว่นฟรี"), body, _call_buttons())
    return _flex("ดูแลแว่นฟรี - เสถียรการแว่น", bubble)


def get_contact_flex():
    body = [
        _point("คุณนก", "085-433-6699 · ดูแลร้าน ออเดอร์ และการจัดส่ง"),
        _point("คุณเสถียร", "092-393-7770 · ช่างตรวจวัดสายตาและประกอบแว่น"),
        {"type": "text", "text": "หรือพิมพ์ข้อความไว้ในแชทนี้ เราจะตอบกลับโดยเร็ว", "size": "sm", "color": BRAND_MUTED, "wrap": True, "margin": "xl"}]
    bubble = _bubble(_brand_header("ติดต่อเรา", "โทรหาร้าน", "เสถียรการแว่น ยินดีให้บริการ"), body, _call_buttons())
    return _flex("โทรหาร้าน - เสถียรการแว่น", bubble)


# ---------- rich menu v3: applied once automatically on server start ----------
RICH_MENU_NAME = "Sathien_v3_single_sheet"
RICH_MENU_MAP_URI = "https://maps.app.goo.gl/4PYEPsbsrqpmZeXy6?g_st=al"

def rich_menu_v3_payload():
    cw, ch = 833, 843
    actions = [
        {"type": "message", "label": "เช็กสถานะแว่น", "text": "ติดตามแว่น / พัสดุ"},
        {"type": "message", "label": "โปรโมชั่น", "text": "โปรโมชั่น"},
        {"type": "message", "label": "บูทสัปดาห์นี้", "text": "พิกัดบูทสัปดาห์นี้"},
        {"type": "uri", "label": "แผนที่ร้าน", "uri": RICH_MENU_MAP_URI},
        {"type": "message", "label": "ดูแลแว่นฟรี", "text": "บริการหลังการขาย"},
        {"type": "message", "label": "โทรหาร้าน", "text": "โทรติดต่อร้าน"},
    ]
    areas = []
    for i, act in enumerate(actions):
        col, row = i % 3, i // 3
        areas.append({"bounds": {"x": col * cw, "y": row * ch, "width": 2500 - 2 * cw if col == 2 else cw,
                                 "height": 1686 - ch if row == 1 else ch}, "action": act})
    return {"size": {"width": 2500, "height": 1686}, "selected": True, "name": RICH_MENU_NAME,
            "chatBarText": "เมนู", "areas": areas}


def ensure_rich_menu_v3():
    """Create + set the v3 rich menu as default once. Old menus are left in place (not deleted)."""
    import requests as _rq
    token = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", CHANNEL_ACCESS_TOKEN).strip()
    if not token or os.getenv("RICH_MENU_AUTO", "on").lower() == "off":
        return
    h = {"Authorization": f"Bearer {token}"}
    try:
        cur = _rq.get("https://api.line.me/v2/bot/user/all/richmenu", headers=h, timeout=10)
        if cur.status_code == 200:
            info = _rq.get(f"https://api.line.me/v2/bot/richmenu/{cur.json().get('richMenuId')}", headers=h, timeout=10)
            if info.status_code == 200 and info.json().get("name") == RICH_MENU_NAME:
                print("[INFO] Rich menu v3 already live", flush=True)
                return  # already live
        created = _rq.post("https://api.line.me/v2/bot/richmenu", headers={**h, "Content-Type": "application/json"},
                           data=json.dumps(rich_menu_v3_payload()), timeout=15)
        created.raise_for_status()
        rm_id = created.json()["richMenuId"]
        with open(os.path.join(os.path.dirname(__file__), "rich_menu_v3.jpg"), "rb") as f:
            up = _rq.post(f"https://api-data.line.me/v2/bot/richmenu/{rm_id}/content",
                          headers={**h, "Content-Type": "image/jpeg"}, data=f.read(), timeout=30)
        up.raise_for_status()
        _rq.post(f"https://api.line.me/v2/bot/user/all/richmenu/{rm_id}", headers=h, timeout=10).raise_for_status()
        print(f"[SUCCESS] Rich menu v3 is now the default ({rm_id})", flush=True)
    except Exception as e:
        print(f"[WARN] Rich menu v3 not applied: {e}", flush=True)


@handler.add(FollowEvent)
def handle_follow(event):
    messaging_api = get_messaging_api()
    if event.source.user_id:
        database.record_line_user(event.source.user_id)
    welcome_text = (
        "ยินดีต้อนรับสู่ เสถียรการแว่น ครับ! 👓\n\n"
        "ขอบคุณที่แวะมาพบกันนะครับ ไม่ว่าจะพบกันที่บูท หรือที่หน้าร้านประจำ\n\n"
        "คุณลูกค้าสามารถแตะที่เมนูด้านล่างเพื่อ:\n"
        "• ดูแผนที่ร้านประจำ (ศูนย์ราชการ อาคาร B)\n"
        "• สอบถามพิกัดออกบูทของคุณพ่อ\n"
        "• ติดตามแว่นและพัสดุ\n"
        "• รับบริการดูแลแว่นตา ล้าง ดัดทรง เปลี่ยนแป้นจมูกฟรีตลอดชีพครับ!"
    )
    messaging_api.reply_message(
        ReplyMessageRequest(
            reply_token=event.reply_token,
            messages=[TextMessage(text=welcome_text)]
        )
    )

@handler.add(MessageEvent, message=TextMessageContent)
def handle_message(event):
    messaging_api = get_messaging_api()
    user_id = event.source.user_id
    if user_id:
        database.record_line_user(user_id)
    user_msg = event.message.text.strip()
    msg = get_reply_for_text(user_msg, user_id)
    if msg is None:
        # Not a menu command: keep a copy so the shop can turn it into an order
        # from the dashboard (e.g. a delivery address). No reply is sent.
        capture_inbox(user_id, "text", text=user_msg, line_message_id=event.message.id)
        return  # left for the shop to answer personally
    messaging_api.reply_message(
        ReplyMessageRequest(
            reply_token=event.reply_token,
            messages=[msg]
        )
    )

@handler.add(MessageEvent, message=ImageMessageContent)
def handle_image(event):
    # Payment slips / photos: no reply, just keep a reference for the dashboard inbox
    capture_inbox(event.source.user_id, "image", line_message_id=event.message.id)

threading_started = False
try:
    import threading as _th
    _th.Thread(target=ensure_rich_menu_v3, daemon=True).start()
except Exception as _e:
    print(f"[WARN] rich menu thread: {_e}")

if __name__ == "__main__":
    port = int(os.getenv("PORT", 5000))
    print(f"Starting Sathien Optics Master Bot on port {port}...")
    app.run(host="0.0.0.0", port=port, debug=False)
