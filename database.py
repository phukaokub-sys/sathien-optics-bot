import sqlite3
import os
import json
import base64
import time
import random
import threading
import urllib.request
import urllib.error
from datetime import datetime
from dotenv import load_dotenv

load_dotenv()

DB_PATH = os.path.join(os.path.dirname(__file__), "sathien_optics.db")
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPO = os.getenv("GITHUB_REPO", "").strip()
GITHUB_DB_BRANCH = os.getenv("GITHUB_DB_BRANCH", "db-storage").strip()

_cloud_lock = threading.Lock()
_cloud_backup_blocked = False

def restore_db_from_cloud(max_retries=3):
    """
    Downloads the persistent database file from GitHub cloud storage branch on startup.
    Retries on transient failures and prevents overwriting remote DB if restore fails cleanly.
    """
    global _cloud_backup_blocked
    token = os.getenv("GITHUB_TOKEN", GITHUB_TOKEN).strip()
    repo = os.getenv("GITHUB_REPO", GITHUB_REPO).strip()
    branch = os.getenv("GITHUB_DB_BRANCH", GITHUB_DB_BRANCH).strip()

    if not token or not repo:
        print("[INFO] Cloud DB persistence not configured (GITHUB_TOKEN/GITHUB_REPO unset). Using local SQLite.")
        return False

    # cache-busting: GitHub can serve a cached (older) copy for up to ~60s after a backup
    url = f"https://api.github.com/repos/{repo}/contents/sathien_optics.db?ref={branch}&_={int(time.time() * 1000)}"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "Sathien-Optics-Bot",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache"
    }

    for attempt in range(max_retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                raw_b64 = data.get("content", "")
                if raw_b64:
                    db_bytes = base64.b64decode(raw_b64)
                    with open(DB_PATH, "wb") as f:
                        f.write(db_bytes)
                    _cloud_backup_blocked = False
                    print(f"[SUCCESS] Restored {len(db_bytes)} bytes of sathien_optics.db from cloud branch '{branch}'!")
                    return True
        except urllib.error.HTTPError as he:
            if he.code == 404:
                _cloud_backup_blocked = False
                print(f"[INFO] Cloud branch '{branch}' has no sathien_optics.db yet. Initializing fresh.")
                return False
            print(f"[WARN] HTTP {he.code} while restoring database (attempt {attempt + 1}/{max_retries}): {he}")
        except Exception as e:
            print(f"[WARN] Error restoring database from cloud (attempt {attempt + 1}/{max_retries}): {e}")

        if attempt < max_retries - 1:
            time.sleep(1.0 * (attempt + 1))

    # Avoid overwriting remote db-storage with an empty fallback DB if restore failed
    if not os.path.exists(DB_PATH):
        _cloud_backup_blocked = True
        print("[ERROR] Cloud DB restore failed without local DB; blocking cloud overwrite to protect existing data.")
    return False


def _upload_to_github_cloud(local_filepath, remote_path, commit_message, timeout=15, max_retries=3):
    """
    Thread-safe upload of any file to GitHub cloud branch 'db-storage' with 409 Conflict retry.
    """
    token = os.getenv("GITHUB_TOKEN", GITHUB_TOKEN).strip()
    repo = os.getenv("GITHUB_REPO", GITHUB_REPO).strip()
    branch = os.getenv("GITHUB_DB_BRANCH", GITHUB_DB_BRANCH).strip()

    if not token or not repo or not os.path.exists(local_filepath):
        return None

    with _cloud_lock:
        try:
            with open(local_filepath, "rb") as f:
                content_b64 = base64.b64encode(f.read()).decode("utf-8")
        except Exception as e:
            print(f"[WARN] Failed reading {local_filepath} for cloud upload: {e}")
            return None

        headers_base = {
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "Sathien-Optics-Bot"
        }

        for attempt in range(max_retries):
            sha = None
            get_url = f"https://api.github.com/repos/{repo}/contents/{remote_path}?ref={branch}"
            get_req = urllib.request.Request(get_url, headers=headers_base)
            try:
                with urllib.request.urlopen(get_req, timeout=8) as r:
                    meta = json.loads(r.read().decode("utf-8"))
                    sha = meta.get("sha")
            except urllib.error.HTTPError as he:
                if he.code != 404:
                    print(f"[WARN] Error fetching remote SHA for {remote_path}: {he.code}")

            payload = {
                "message": commit_message,
                "content": content_b64,
                "branch": branch
            }
            if sha:
                payload["sha"] = sha

            put_url = f"https://api.github.com/repos/{repo}/contents/{remote_path}"
            put_req = urllib.request.Request(
                put_url,
                data=json.dumps(payload).encode("utf-8"),
                headers={**headers_base, "Content-Type": "application/json"},
                method="PUT"
            )
            try:
                with urllib.request.urlopen(put_req, timeout=timeout) as r:
                    res = json.loads(r.read().decode("utf-8"))
                    download_url = res.get("content", {}).get("download_url") or f"https://raw.githubusercontent.com/{repo}/{branch}/{remote_path}"
                    commit_sha = res.get("commit", {}).get("sha", "")[:8]
                    print(f"[SUCCESS] Cloud synced {remote_path} -> branch '{branch}' (Commit: {commit_sha})")
                    return download_url
            except urllib.error.HTTPError as he:
                if he.code == 409 and attempt < max_retries - 1:
                    wait_s = 0.6 * (attempt + 1) + random.uniform(0.1, 0.4)
                    print(f"[INFO] Cloud branch busy (409) for {remote_path}, retrying in {wait_s:.1f}s...")
                    time.sleep(wait_s)
                    continue
                print(f"[WARN] Failed to upload {remote_path} to cloud: HTTP {he.code} {he.reason}")
                return None
            except Exception as e:
                print(f"[WARN] Failed to upload {remote_path} to cloud: {e}")
                return None

    return None


def backup_db_to_cloud():
    """
    Uploads the latest SQLite database file to GitHub cloud storage branch.
    """
    if _cloud_backup_blocked:
        print("[WARN] Cloud backup skipped because startup restore failed without a local DB.")
        return False
    return bool(_upload_to_github_cloud(
        DB_PATH,
        "sathien_optics.db",
        "Automated SQLite database cloud backup [skip ci]",
        timeout=12
    ))


def async_backup_db():
    """
    Triggers asynchronous backup in a daemon thread so it never blocks web requests.
    """
    threading.Thread(target=backup_db_to_cloud, daemon=True).start()


def upload_file_to_cloud(local_filepath, remote_path):
    """
    Uploads any media file (image/slip/promo) to the persistent GitHub cloud branch 'db-storage'.
    Returns the permanent public raw URL or None.
    """
    return _upload_to_github_cloud(
        local_filepath,
        remote_path,
        f"Upload cloud media {remote_path} [skip ci]",
        timeout=15
    )


def async_upload_file_to_cloud(local_filepath, remote_path):
    """
    Triggers asynchronous media upload in background thread.
    """
    threading.Thread(target=upload_file_to_cloud, args=(local_filepath, remote_path), daemon=True).start()


def restore_file_from_cloud(remote_path, local_filepath):
    """
    Fetches a missing file from GitHub 'db-storage' branch and saves locally.
    """
    token = os.getenv("GITHUB_TOKEN", GITHUB_TOKEN).strip()
    repo = os.getenv("GITHUB_REPO", GITHUB_REPO).strip()
    branch = os.getenv("GITHUB_DB_BRANCH", GITHUB_DB_BRANCH).strip()

    if not repo:
        return False

    try:
        raw_url = f"https://raw.githubusercontent.com/{repo}/{branch}/{remote_path}"
        req = urllib.request.Request(
            raw_url,
            headers={
                "Authorization": f"token {token}" if token else "",
                "User-Agent": "Sathien-Optics-Bot"
            }
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = resp.read()
            os.makedirs(os.path.dirname(local_filepath), exist_ok=True)
            with open(local_filepath, "wb") as f:
                f.write(data)
            print(f"[SUCCESS] Restored {len(data)} bytes of {remote_path} from cloud storage!")
            return True
    except Exception as e:
        print(f"[INFO] Could not restore {remote_path} from cloud: {e}")
        return False


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    # Attempt restore from cloud storage before opening db
    restore_db_from_cloud()

    conn = get_db()
    cursor = conn.cursor()

    # 1. Orders table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_no TEXT UNIQUE,
        line_user_id TEXT,
        customer_name TEXT,
        phone TEXT,
        address TEXT,
        order_details TEXT,
        status TEXT DEFAULT 'รับคำสั่งตัดแล้ว',
        tracking_no TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # 2. Booth Schedule table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS booth_schedules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date_range TEXT,
        location TEXT,
        note TEXT,
        is_active INTEGER DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # 3. Prescriptions & Family Eye Exam table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS prescriptions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        line_user_id TEXT,
        phone TEXT,
        customer_name TEXT,
        patient_name TEXT,
        relation TEXT DEFAULT 'เจ้าของบัญชี',
        exam_date TEXT,
        sph_r TEXT,
        cyl_r TEXT,
        axis_r TEXT,
        add_r TEXT,
        sph_l TEXT,
        cyl_l TEXT,
        axis_l TEXT,
        add_l TEXT,
        pd TEXT,
        image_url TEXT,
        notes TEXT,
        examiner TEXT DEFAULT 'คุณเสถียร',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # Auto migrate columns if table was created in older version
    cursor.execute("PRAGMA table_info(prescriptions)")
    existing_cols = [c[1] for c in cursor.fetchall()]
    new_cols = [
        ("line_user_id", "TEXT"),
        ("patient_name", "TEXT"),
        ("relation", "TEXT DEFAULT 'เจ้าของบัญชี'"),
        ("sph_r", "TEXT"),
        ("cyl_r", "TEXT"),
        ("axis_r", "TEXT"),
        ("add_r", "TEXT"),
        ("sph_l", "TEXT"),
        ("cyl_l", "TEXT"),
        ("axis_l", "TEXT"),
        ("add_l", "TEXT"),
        ("pd", "TEXT"),
        ("notes", "TEXT"),
        ("examiner", "TEXT DEFAULT 'คุณเสถียร'"),
    ]
    for col_name, col_type in new_cols:
        if col_name not in existing_cols:
            cursor.execute(f"ALTER TABLE prescriptions ADD COLUMN {col_name} {col_type}")

    # 5. Promotions table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS promotions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT,
        price TEXT,
        tag TEXT,
        color TEXT DEFAULT '#EA580C',
        details TEXT,
        image_url TEXT,
        is_active INTEGER DEFAULT 1,
        sort_order INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # Migration for promotions image_url column
    try:
        cursor.execute("ALTER TABLE promotions ADD COLUMN image_url TEXT")
    except Exception:
        pass

    # Seed default promotions if empty
    cursor.execute("SELECT COUNT(*) FROM promotions")
    if cursor.fetchone()[0] == 0:
        default_promos = [
            ("ชุดตัดแว่นเริ่มต้น", "990", "🔥 โปรสุดคุ้ม ยอดนิยม", "#EA580C", 
             "✨ กรอบแว่นแฟชั่น น้ำหนักเบา (เลือกได้ทั้งร้าน)\n✨ เลนส์ Multicoat สารเคลือบตัดแสงสะท้อน\n✨ ป้องกันรอยขีดข่วน + ภาพคมชัดสบายตา\n✨ ตรวจวัดสายตาฟรีด้วยระบบคอมพิวเตอร์\n🎁 ฟรีกล่องใส่แว่น + ผ้าเช็ดเลนส์ไมโครไฟเบอร์", 1, 1),
            ("ชุดถนอมสายตา Blue Block", "1,490", "💻 สำหรับคนทำงานหน้าจอ", "#2563EB", 
             "✨ กรอบแว่น TR90 ยืดหยุ่น ทนทาน ไม่บีบขมับ\n✨ เลนส์กรองแสงสีฟ้า 100% จากจอคอมและมือถือ\n✨ ลดอาการตาล้า แสบตา ปวดศีรษะจากการจ้องจอนาน\n✨ ตรวจวัดสายตาฟรีด้วยระบบคอมพิวเตอร์\n🎁 ฟรีกล่องใส่แว่น + ผ้าเช็ดเลนส์ไมโครไฟเบอร์", 1, 2),
            ("ชุดออกแดดเปลี่ยนสี Auto", "1,990", "☀️ 2-in-1 แว่นสายตา+กันแดด", "#7C3AED", 
             "✨ ในร่มเป็นเลนส์ใส ออกแดดปรับเข้มเป็นกันแดดอัตโนมัติ\n✨ ป้องกันรังสี UV400 ได้ 100% ปกป้องจอประสาทตา\n✨ ตัดแสงสะท้อน สบายตาทุกสภาพแสง ไม่ต้องสลับแว่น\n✨ ตรวจวัดสายตาฟรีด้วยระบบคอมพิวเตอร์\n🎁 ฟรีกล่องใส่แว่น + ผ้าเช็ดเลนส์ไมโครไฟเบอร์", 1, 3),
            ("ชุดเลนส์โปรเกรสซีฟ", "3,500", "👑 สบายตา มองใกล้-ไกลไร้รอยต่อ", "#BE185D", 
             "✨ สำหรับผู้มีสายตายาวตามวัย (40+) มองใกล้-ไกลครบในอันเดียว\n✨ เลนส์ไร้รอยต่อ บุคลิกภาพดี ไม่ต้องคอยถอดแว่นเข้า-ออก\n✨ ปรับฟิตติ้งโครงสร้างเลนส์เฉพาะบุคคลโดย คุณเสถียร\n✨ รับประกันความสบายตา ดัดทรง ปรับแต่งฟรีตลอดชีพ\n🎁 ฟรีกล่องใส่แว่นพรีเมียม + ผ้าไมโครไฟเบอร์", 1, 4)
        ]
        cursor.executemany("""
        INSERT INTO promotions (title, price, tag, color, details, is_active, sort_order)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """, default_promos)

    # 4. Line users table (Tracks active LINE users for easy auto-linking)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS line_users (
        user_id TEXT PRIMARY KEY,
        display_name TEXT,
        phone TEXT,
        last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # 6. Admin subscribers table (Receives instant LINE push notifications for orders/slips)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS admin_subscribers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        line_user_id TEXT UNIQUE NOT NULL,
        name TEXT DEFAULT 'แอดมิน',
        role TEXT DEFAULT 'ผู้ดูแลร้าน',
        is_active INTEGER DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # 7. Appointments table (Home Studio & Gov Center booking)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS appointments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        booking_no TEXT UNIQUE,
        line_user_id TEXT,
        customer_name TEXT,
        phone TEXT,
        preferred_location TEXT DEFAULT 'สตูดิโอที่บ้าน (ติวานนท์-รังสิต)',
        booking_date TEXT,
        booking_time TEXT,
        service_type TEXT DEFAULT 'ตรวจวัดสายตาประกอบแว่น',
        notes TEXT,
        status TEXT DEFAULT 'รอยืนยันนัดหมาย',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # Seed default booth schedule if empty
    cursor.execute("SELECT COUNT(*) FROM booth_schedules")
    if cursor.fetchone()[0] == 0:
        cursor.execute("""
        INSERT INTO booth_schedules (date_range, location, note, is_active)
        VALUES ('สัปดาห์นี้', 'ศูนย์ราชการเฉลิมพระเกียรติฯ อาคาร B (ร้านประจำ ชั้นล่าง ตรงข้าม AIS)', 'เปิดวันจันทร์ - ศุกร์ 08:30 - 15:00 น.', 1)
        """)

    # Seed verified shop admins so alerts are delivered immediately
    default_admins = [
        ("Uabb7ed0d05d8b7fc7acfa833b8f35825", "คุณภูเขา (แอดมิน)", "ผู้ดูแลระบบ"),
        ("U1e144d473da3315db0e73ba163ea97f2", "คุณนก (เสถียรการแว่น)", "เจ้าของร้าน/ผู้จัดการ")
    ]
    for uid, adm_name, adm_role in default_admins:
        cursor.execute("""
        INSERT INTO admin_subscribers (line_user_id, name, role, is_active)
        VALUES (?, ?, ?, 1)
        ON CONFLICT(line_user_id) DO UPDATE SET
            name = excluded.name,
            role = excluded.role,
            is_active = 1
        """, (uid, adm_name, adm_role))

    # Clean up dummy test subscribers
    cursor.execute("DELETE FROM admin_subscribers WHERE line_user_id LIKE 'Utest_%'")

    conn.commit()
    conn.close()
    print("Database initialized successfully at:", DB_PATH)

# LINE User tracking functions
def record_line_user(user_id, display_name="", phone=""):
    if not user_id:
        return
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
    INSERT INTO line_users (user_id, display_name, phone, last_seen)
    VALUES (?, ?, ?, CURRENT_TIMESTAMP)
    ON CONFLICT(user_id) DO UPDATE SET
        display_name = CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE display_name END,
        phone = CASE WHEN excluded.phone != '' THEN excluded.phone ELSE phone END,
        last_seen = CURRENT_TIMESTAMP
    """, (user_id, display_name, phone))
    conn.commit()
    conn.close()

def get_latest_line_user():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT user_id FROM line_users ORDER BY last_seen DESC LIMIT 1")
    row = cursor.fetchone()
    conn.close()
    return row["user_id"] if row else ""

def get_all_line_users():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT user_id, display_name, phone, last_seen FROM line_users ORDER BY last_seen DESC LIMIT 30")
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def link_user_phone(phone, user_id):
    if not phone or not user_id:
        return
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE line_users SET phone = ? WHERE user_id = ?", (phone, user_id))
    cursor.execute("UPDATE orders SET line_user_id = ? WHERE phone LIKE ? AND (line_user_id IS NULL OR line_user_id = '')", (user_id, f"%{phone}%"))
    conn.commit()
    conn.close()

# Order functions
def create_order(line_user_id, customer_name, phone, address, order_details=""):
    conn = get_db()
    cursor = conn.cursor()
    order_no = f"SO-{datetime.now().strftime('%y%m%d')}-{phone[-4:] if len(phone) >= 4 else '0000'}"
    
    # If line_user_id is missing, try to auto-resolve from phone or latest active user
    if not line_user_id:
        cursor.execute("SELECT user_id FROM line_users WHERE phone LIKE ? LIMIT 1", (f"%{phone[-8:]}%",))
        row = cursor.fetchone()
        if row:
            line_user_id = row["user_id"]
        # PRIVACY: never guess "whoever messaged last" - that sent other people's
        # name/phone/address to the wrong customer. Unknown stays empty.

    cursor.execute("""
    INSERT INTO orders (order_no, line_user_id, customer_name, phone, address, order_details, status)
    VALUES (?, ?, ?, ?, ?, ?, 'กำลังสั่งเลนส์/ตัดประกอบ')
    ON CONFLICT(order_no) DO UPDATE SET
        line_user_id = CASE WHEN excluded.line_user_id != '' THEN excluded.line_user_id ELSE line_user_id END,
        customer_name = excluded.customer_name,
        address = excluded.address,
        updated_at = CURRENT_TIMESTAMP
    """, (order_no, line_user_id, customer_name, phone, address, order_details))
    conn.commit()
    conn.close()
    async_backup_db()
    return order_no

def get_order_by_phone(phone):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM orders WHERE phone LIKE ? ORDER BY id DESC LIMIT 1", (f"%{phone.strip()}%",))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None

def get_recent_orders():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 20")
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def update_order_status(order_id, status, tracking_no=""):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
    UPDATE orders 
    SET status = ?, tracking_no = ?, updated_at = CURRENT_TIMESTAMP
    WHERE id = ?
    """, (status, tracking_no, order_id))
    conn.commit()
    conn.close()
    async_backup_db()

# Booth schedule functions
def get_active_schedules():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM booth_schedules WHERE is_active = 1 ORDER BY id DESC")
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def add_booth_schedule(date_range, location, note=""):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
    INSERT INTO booth_schedules (date_range, location, note, is_active)
    VALUES (?, ?, ?, 1)
    """, (date_range, location, note))
    conn.commit()
    conn.close()
    async_backup_db()

# Prescription & Family Member Eye Exam functions
def add_prescription(line_user_id, phone, customer_name, patient_name, relation, 
                     sph_r="", cyl_r="", axis_r="", add_r="",
                     sph_l="", cyl_l="", axis_l="", add_l="",
                     pd="", image_url="", notes="", exam_date="", examiner="คุณเสถียร"):
    conn = get_db()
    cursor = conn.cursor()
    if not exam_date:
        exam_date = datetime.now().strftime("%d/%m/%Y")
    if not patient_name:
        patient_name = customer_name or "คุณลูกค้า"
    if not customer_name:
        customer_name = patient_name
    if not relation:
        relation = "เจ้าของบัญชี"
    if not examiner:
        examiner = "คุณเสถียร (ช่างผู้เชี่ยวชาญ)"

    # If line_user_id is not provided, try to find from phone only
    if not line_user_id and phone:
        cursor.execute("SELECT user_id FROM line_users WHERE phone LIKE ? LIMIT 1", (f"%{phone[-8:]}%",))
        row = cursor.fetchone()
        if row:
            line_user_id = row["user_id"]
        else:
            line_user_id = ""

    cursor.execute("""
    INSERT INTO prescriptions (
        line_user_id, phone, customer_name, patient_name, relation, exam_date,
        sph_r, cyl_r, axis_r, add_r,
        sph_l, cyl_l, axis_l, add_l,
        pd, image_url, notes, examiner
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        line_user_id, phone, customer_name, patient_name, relation, exam_date,
        sph_r, cyl_r, axis_r, add_r,
        sph_l, cyl_l, axis_l, add_l,
        pd, image_url, notes, examiner
    ))
    rx_id = cursor.lastrowid
    conn.commit()
    conn.close()
    async_backup_db()
    return rx_id, line_user_id

def get_prescriptions_by_user(user_id=None, phone=None):
    conn = get_db()
    cursor = conn.cursor()
    # Auto-resolve phone from line_users if phone was not explicitly passed
    if user_id and not phone:
        cursor.execute("SELECT phone FROM line_users WHERE user_id = ?", (user_id,))
        p_row = cursor.fetchone()
        if p_row and p_row["phone"]:
            phone = p_row["phone"]

    rows = []
    if user_id and phone:
        cursor.execute("""
        SELECT * FROM prescriptions 
        WHERE line_user_id = ? OR phone LIKE ? 
        ORDER BY id DESC
        """, (user_id, f"%{phone[-8:]}%"))
        rows = cursor.fetchall()
    elif user_id:
        cursor.execute("""
        SELECT * FROM prescriptions 
        WHERE line_user_id = ? 
        ORDER BY id DESC
        """, (user_id,))
        rows = cursor.fetchall()
    elif phone:
        cursor.execute("""
        SELECT * FROM prescriptions 
        WHERE phone LIKE ? 
        ORDER BY id DESC
        """, (f"%{phone[-8:]}%",))
        rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_all_prescriptions(limit=30):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM prescriptions ORDER BY id DESC LIMIT ?", (limit,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def delete_prescription(rx_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM prescriptions WHERE id = ?", (rx_id,))
    conn.commit()
    conn.close()
    async_backup_db()

# Promotion functions
def get_active_promotions():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM promotions WHERE is_active = 1 ORDER BY sort_order ASC, id ASC")
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_all_promotions():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM promotions ORDER BY sort_order ASC, id ASC")
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def add_promotion(title, price, tag, color="#EA580C", details="", sort_order=0, image_url=""):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
    INSERT INTO promotions (title, price, tag, color, details, sort_order, image_url, is_active)
    VALUES (?, ?, ?, ?, ?, ?, ?, 1)
    """, (title, price, tag, color, details, sort_order, image_url))
    promo_id = cursor.lastrowid
    conn.commit()
    conn.close()
    async_backup_db()
    return promo_id

def update_promotion(promo_id, title, price, tag, color="#EA580C", details="", sort_order=0, image_url="", is_active=1):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
    UPDATE promotions 
    SET title = ?, price = ?, tag = ?, color = ?, details = ?, sort_order = ?, image_url = ?, is_active = ?
    WHERE id = ?
    """, (title, price, tag, color, details, sort_order, image_url, is_active, promo_id))
    conn.commit()
    conn.close()
    async_backup_db()

def delete_promotion(promo_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM promotions WHERE id = ?", (promo_id,))
    conn.commit()
    conn.close()
    async_backup_db()

# Admin subscriber functions
def register_admin_subscriber(line_user_id, name="แอดมิน", role="ผู้ดูแลร้าน"):
    if not line_user_id:
        return False
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
    INSERT INTO admin_subscribers (line_user_id, name, role, is_active)
    VALUES (?, ?, ?, 1)
    ON CONFLICT(line_user_id) DO UPDATE SET
        name = CASE WHEN excluded.name != '' THEN excluded.name ELSE name END,
        role = CASE WHEN excluded.role != '' THEN excluded.role ELSE role END,
        is_active = 1
    """, (line_user_id, name, role))
    conn.commit()
    conn.close()
    async_backup_db()
    return True

def get_active_admin_subscribers():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id, line_user_id, name, role, created_at FROM admin_subscribers WHERE is_active = 1")
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_all_admin_subscribers():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id, line_user_id, name, role, is_active, created_at FROM admin_subscribers ORDER BY created_at DESC")
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def delete_admin_subscriber(subscriber_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM admin_subscribers WHERE id = ?", (subscriber_id,))
    conn.commit()
    conn.close()
    async_backup_db()

def toggle_admin_subscriber(subscriber_id, is_active):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE admin_subscribers SET is_active = ? WHERE id = ?", (is_active, subscriber_id))
    conn.commit()
    conn.close()
    async_backup_db()

# Appointment functions (Home Studio & Gov Center)
def create_appointment(line_user_id, customer_name, phone, preferred_location, booking_date, booking_time, service_type="ตรวจวัดสายตาประกอบแว่น", notes=""):
    conn = get_db()
    cursor = conn.cursor()
    booking_no = f"AP-{datetime.now().strftime('%y%m%d')}-{phone[-4:] if len(phone) >= 4 else '0000'}"
    
    if not line_user_id and phone:
        cursor.execute("SELECT user_id FROM line_users WHERE phone LIKE ? LIMIT 1", (f"%{phone[-8:]}%",))
        row = cursor.fetchone()
        if row:
            line_user_id = row["user_id"]
        # PRIVACY: never guess "whoever messaged last" - that sent other people's
        # name/phone/address to the wrong customer. Unknown stays empty.

    cursor.execute("""
    INSERT INTO appointments (booking_no, line_user_id, customer_name, phone, preferred_location, booking_date, booking_time, service_type, notes, status)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'รอยืนยันนัดหมาย')
    """, (booking_no, line_user_id, customer_name, phone, preferred_location, booking_date, booking_time, service_type, notes))
    conn.commit()
    conn.close()
    async_backup_db()
    return booking_no

def get_recent_appointments(limit=30):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM appointments ORDER BY id DESC LIMIT ?", (limit,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def update_appointment_status(appointment_id, status):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE appointments SET status = ? WHERE id = ?", (status, appointment_id))
    conn.commit()
    conn.close()
    async_backup_db()

def delete_appointment(appointment_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM appointments WHERE id = ?", (appointment_id,))
    conn.commit()
    conn.close()
    async_backup_db()

# ============================================================
# v2 additions (Nov 2026) - only ADD tables/columns, never drop
# ============================================================
_backup_timer = None
_backup_timer_lock = threading.Lock()

def debounced_backup(delay_seconds=90):
    """Group many small writes (e.g. incoming chat messages) into one cloud backup."""
    global _backup_timer
    with _backup_timer_lock:
        if _backup_timer and _backup_timer.is_alive():
            return
        _backup_timer = threading.Timer(delay_seconds, backup_db_to_cloud)
        _backup_timer.daemon = True
        _backup_timer.start()

def _add_column(cursor, table, column, ddl):
    cols = [r[1] for r in cursor.execute(f"PRAGMA table_info({table})").fetchall()]
    if column not in cols:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

def migrate_v2():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS inbox_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        line_user_id TEXT NOT NULL,
        msg_type TEXT DEFAULT 'text',
        text TEXT,
        line_message_id TEXT,
        used_order_id INTEGER,
        dismissed INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_inbox_user ON inbox_messages(line_user_id, created_at)")
    _add_column(cur, "orders", "due_date", "TEXT")
    _add_column(cur, "orders", "delivery", "TEXT DEFAULT 'ship'")
    _add_column(cur, "orders", "notify_customer", "INTEGER DEFAULT 1")
    _add_column(cur, "orders", "notified_stage", "INTEGER DEFAULT 0")
    _add_column(cur, "promotions", "expires_on", "TEXT")
    _add_column(cur, "line_users", "picture_url", "TEXT")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS push_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        to_user TEXT,
        reason TEXT,
        ok INTEGER DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS promo_images (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        promo_id INTEGER NOT NULL,
        image_url TEXT NOT NULL,
        caption TEXT DEFAULT '',
        sort_order INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    conn.commit()
    conn.close()

# ---------- Order stages (3 simple steps) ----------
STAGE_LABELS = {1: "กำลังทำแว่น", 2: "แว่นเสร็จแล้ว", 3: "ส่งแล้ว"}

def order_stage(status):
    """Map any old or new status text to 1/2/3 without changing stored data."""
    s = status or ""
    if any(k in s for k in ["จัดส่งแล้ว", "ส่งแล้ว", "ส่งมอบ", "รับแล้ว", "รับแว่นแล้ว"]):
        return 3
    if "เสร็จ" in s or "พร้อมรับ" in s:
        return 2
    return 1

def _unique_order_no(cursor, phone):
    base = f"SO-{datetime.now().strftime('%y%m%d')}-{phone[-4:] if len(phone) >= 4 else '0000'}"
    order_no, n = base, 2
    while cursor.execute("SELECT 1 FROM orders WHERE order_no = ?", (order_no,)).fetchone():
        order_no = f"{base}-{n}"
        n += 1
    return order_no

def create_order_v2(line_user_id, customer_name, phone, address, order_details="",
                    delivery="ship", due_date="", notify_customer=1, inbox_ids=None):
    conn = get_db()
    cur = conn.cursor()
    order_no = _unique_order_no(cur, phone)
    cur.execute("""
    INSERT INTO orders (order_no, line_user_id, customer_name, phone, address, order_details,
                        status, due_date, delivery, notify_customer, notified_stage)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
    """, (order_no, line_user_id or "", customer_name, phone, address, order_details,
          STAGE_LABELS[1], due_date, delivery, 1 if notify_customer else 0))
    order_id = cur.lastrowid
    if inbox_ids:
        cur.executemany("UPDATE inbox_messages SET used_order_id = ? WHERE id = ?",
                        [(order_id, int(i)) for i in inbox_ids])
    if line_user_id and phone:
        cur.execute("UPDATE line_users SET phone = ? WHERE user_id = ?", (phone, line_user_id))
    conn.commit()
    conn.close()
    async_backup_db()
    return order_id, order_no

def get_order(order_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    conn.close()
    return dict(row) if row else None

def get_orders_for_board(limit=200):
    conn = get_db()
    rows = conn.execute("SELECT * FROM orders ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d["stage"] = order_stage(d.get("status"))
        out.append(d)
    return out

def update_order_fields(order_id, **fields):
    allowed = {"customer_name", "phone", "address", "order_details", "due_date",
               "delivery", "notify_customer", "tracking_no", "status", "notified_stage", "line_user_id"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return
    conn = get_db()
    cols = ", ".join(f"{k} = ?" for k in sets)
    conn.execute(f"UPDATE orders SET {cols}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                 (*sets.values(), order_id))
    conn.commit()
    conn.close()
    async_backup_db()

def get_orders_by_user(line_user_id, limit=10):
    if not line_user_id:
        return []
    conn = get_db()
    rows = conn.execute("SELECT * FROM orders WHERE line_user_id = ? ORDER BY id DESC LIMIT ?",
                        (line_user_id, limit)).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def find_orders_by_phone_or_no(query, limit=5):
    q = (query or "").strip().upper()
    digits = "".join(ch for ch in q if ch.isdigit())
    conn = get_db()
    if q.startswith("SO-"):
        rows = conn.execute("SELECT * FROM orders WHERE UPPER(order_no) = ?", (q,)).fetchall()
    elif len(digits) in (9, 10):
        rows = conn.execute("SELECT * FROM orders WHERE REPLACE(REPLACE(phone,'-',''),' ','') LIKE ? ORDER BY id DESC LIMIT ?",
                            (f"%{digits[-9:]}", limit)).fetchall()
    else:
        rows = []
    conn.close()
    return [dict(r) for r in rows]

def bind_orders_to_user(order_ids, line_user_id):
    """Link orders to a LINE account only if they are not linked to someone else yet."""
    if not order_ids or not line_user_id:
        return
    conn = get_db()
    conn.executemany("UPDATE orders SET line_user_id = ? WHERE id = ? AND (line_user_id IS NULL OR line_user_id = '')",
                     [(line_user_id, i) for i in order_ids])
    conn.commit()
    conn.close()
    async_backup_db()

# ---------- Inbox (customer chat messages the bot can see) ----------
INBOX_KEEP_DAYS = 30

def add_inbox_message(line_user_id, msg_type, text="", line_message_id=""):
    if not line_user_id:
        return
    conn = get_db()
    conn.execute("INSERT INTO inbox_messages (line_user_id, msg_type, text, line_message_id) VALUES (?, ?, ?, ?)",
                 (line_user_id, msg_type, text, line_message_id))
    conn.commit()
    conn.close()
    debounced_backup()

def purge_old_inbox():
    """Only removes chat copies that were never turned into an order (privacy). Orders are kept."""
    conn = get_db()
    cur = conn.execute(f"DELETE FROM inbox_messages WHERE used_order_id IS NULL AND created_at < datetime('now', '-{INBOX_KEEP_DAYS} days')")
    removed = cur.rowcount
    conn.commit()
    conn.close()
    return removed

def get_inbox_threads(hours=72, limit_users=40):
    conn = get_db()
    rows = conn.execute(f"""
    SELECT m.*, u.display_name, u.picture_url, u.phone AS known_phone
    FROM inbox_messages m LEFT JOIN line_users u ON u.user_id = m.line_user_id
    WHERE m.dismissed = 0 AND m.used_order_id IS NULL
      AND m.created_at >= datetime('now', '-{int(hours)} hours')
    ORDER BY m.created_at ASC
    """).fetchall()
    conn.close()
    threads = {}
    for r in rows:
        d = dict(r)
        t = threads.setdefault(d["line_user_id"], {
            "line_user_id": d["line_user_id"], "display_name": d.get("display_name") or "ลูกค้า LINE",
            "picture_url": d.get("picture_url") or "", "known_phone": d.get("known_phone") or "",
            "messages": []})
        t["messages"].append({"id": d["id"], "type": d["msg_type"], "text": d.get("text") or "",
                              "line_message_id": d.get("line_message_id") or "", "created_at": d["created_at"]})
    out = sorted(threads.values(), key=lambda t: t["messages"][-1]["created_at"], reverse=True)
    return out[:limit_users]

def dismiss_inbox_user(line_user_id):
    conn = get_db()
    conn.execute("UPDATE inbox_messages SET dismissed = 1 WHERE line_user_id = ? AND used_order_id IS NULL", (line_user_id,))
    conn.commit()
    conn.close()
    debounced_backup(5)

def update_line_user_profile(user_id, display_name="", picture_url=""):
    if not user_id:
        return
    conn = get_db()
    conn.execute("""
    INSERT INTO line_users (user_id, display_name, picture_url, last_seen) VALUES (?, ?, ?, CURRENT_TIMESTAMP)
    ON CONFLICT(user_id) DO UPDATE SET
        display_name = CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE display_name END,
        picture_url = CASE WHEN excluded.picture_url != '' THEN excluded.picture_url ELSE picture_url END,
        last_seen = CURRENT_TIMESTAMP
    """, (user_id, display_name, picture_url))
    conn.commit()
    conn.close()

def get_line_user(user_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM line_users WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None

# ---------- Promotions & booth helpers ----------
def get_customer_promotions():
    today = datetime.now().strftime("%Y-%m-%d")
    conn = get_db()
    rows = conn.execute("""SELECT * FROM promotions WHERE is_active = 1
                           AND (expires_on IS NULL OR expires_on = '' OR expires_on >= ?)
                           ORDER BY sort_order ASC, id ASC""", (today,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def save_promotion(promo_id, title, price, tag, details, color, image_url, expires_on, is_active):
    conn = get_db()
    cur = conn.cursor()
    if promo_id:
        cur.execute("""UPDATE promotions SET title=?, price=?, tag=?, details=?, color=?, image_url=?,
                       expires_on=?, is_active=? WHERE id=?""",
                    (title, price, tag, details, color, image_url, expires_on, is_active, promo_id))
    else:
        top = cur.execute("SELECT COALESCE(MIN(sort_order), 0) FROM promotions").fetchone()[0]
        cur.execute("""INSERT INTO promotions (title, price, tag, details, color, image_url, expires_on, is_active, sort_order)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (title, price, tag, details, color, image_url, expires_on, is_active, top - 1))
        promo_id = cur.lastrowid
    conn.commit()
    conn.close()
    async_backup_db()
    return promo_id

def get_promotion(promo_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM promotions WHERE id = ?", (promo_id,)).fetchone()
    conn.close()
    return dict(row) if row else None

def set_promotion_active(promo_id, is_active):
    conn = get_db()
    conn.execute("UPDATE promotions SET is_active = ? WHERE id = ?", (1 if is_active else 0, promo_id))
    conn.commit()
    conn.close()
    async_backup_db()

def reorder_promotions(ordered_ids):
    conn = get_db()
    conn.executemany("UPDATE promotions SET sort_order = ? WHERE id = ?",
                     [(i, int(pid)) for i, pid in enumerate(ordered_ids)])
    conn.commit()
    conn.close()
    async_backup_db()

def get_all_schedules():
    conn = get_db()
    rows = conn.execute("SELECT * FROM booth_schedules ORDER BY is_active DESC, id DESC LIMIT 30").fetchall()
    conn.close()
    return [dict(r) for r in rows]

def save_booth_schedule(schedule_id, date_range, location, note, is_active=1):
    conn = get_db()
    if schedule_id:
        conn.execute("UPDATE booth_schedules SET date_range=?, location=?, note=?, is_active=? WHERE id=?",
                     (date_range, location, note, is_active, schedule_id))
    else:
        conn.execute("INSERT INTO booth_schedules (date_range, location, note, is_active) VALUES (?, ?, ?, ?)",
                     (date_range, location, note, is_active))
    conn.commit()
    conn.close()
    async_backup_db()

# ---------- Promotion product photos (gallery) ----------
PROMO_IMAGES_MAX = 8

def get_promo_images(promo_id):
    conn = get_db()
    rows = conn.execute("SELECT * FROM promo_images WHERE promo_id = ? ORDER BY sort_order ASC, id ASC", (promo_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_promo_images_map(promo_ids):
    if not promo_ids:
        return {}
    conn = get_db()
    q = ",".join("?" * len(promo_ids))
    rows = conn.execute(f"SELECT * FROM promo_images WHERE promo_id IN ({q}) ORDER BY sort_order ASC, id ASC", list(promo_ids)).fetchall()
    conn.close()
    out = {}
    for r in rows:
        out.setdefault(r["promo_id"], []).append(dict(r))
    return out

def add_promo_image(promo_id, image_url, caption=""):
    conn = get_db()
    cur = conn.cursor()
    n = cur.execute("SELECT COUNT(*) FROM promo_images WHERE promo_id = ?", (promo_id,)).fetchone()[0]
    if n >= PROMO_IMAGES_MAX:
        conn.close()
        return None
    cur.execute("INSERT INTO promo_images (promo_id, image_url, caption, sort_order) VALUES (?, ?, ?, ?)",
                (promo_id, image_url, caption, n))
    img_id = cur.lastrowid
    conn.commit()
    conn.close()
    async_backup_db()
    return img_id

def update_promo_image_caption(img_id, caption):
    conn = get_db()
    conn.execute("UPDATE promo_images SET caption = ? WHERE id = ?", (caption, img_id))
    conn.commit()
    conn.close()
    async_backup_db()

def delete_promo_image(img_id):
    conn = get_db()
    conn.execute("DELETE FROM promo_images WHERE id = ?", (img_id,))
    conn.commit()
    conn.close()
    async_backup_db()

# ---------- LINE push log (every message that uses the monthly quota) ----------
def log_push(to_user, reason, ok=True):
    conn = get_db()
    conn.execute("INSERT INTO push_log (to_user, reason, ok) VALUES (?, ?, ?)", (to_user, reason, 1 if ok else 0))
    conn.commit()
    conn.close()
    debounced_backup(30)

def get_push_log(limit=30):
    conn = get_db()
    rows = conn.execute("""
    SELECT p.*, u.display_name FROM push_log p LEFT JOIN line_users u ON u.user_id = p.to_user
    ORDER BY p.id DESC LIMIT ?""", (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def count_push_this_month():
    conn = get_db()
    n = conn.execute("""SELECT COUNT(*) FROM push_log WHERE ok = 1
                        AND created_at >= datetime('now', 'start of month')""").fetchone()[0]
    conn.close()
    return n

if __name__ == "__main__":
    init_db()
