
from fastapi import (
   FastAPI, HTTPException, Request, Depends, UploadFile, File, Form
)
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse
from starlette.middleware.sessions import SessionMiddleware
from pydantic import BaseModel
from pathlib import Path
from datetime import datetime, timedelta
from urllib.parse import urlparse, urlencode
from urllib.request import Request as URLRequestHTTP, urlopen
import ollama
import json
import re
from io import BytesIO
import ipaddress
import sqlite3
import secrets
import os
import smtplib
from email.message import EmailMessage
from dotenv import load_dotenv
from fastapi import UploadFile, File, Form
from io import BytesIO


# =====================================
# CONFIGURATION
# =====================================

app = FastAPI(
    title="CyberGuard AI",
    description="AI-Powered Cybersecurity Assistant",
    version="3.5.0"
)

BASE_DIR = Path(__file__).resolve().parent
DATABASE = BASE_DIR / "cyberguard.db"

load_dotenv(BASE_DIR / ".env")

TURNSTILE_SITE_KEY = os.getenv(
    "TURNSTILE_SITE_KEY", ""
).strip()

TURNSTILE_SECRET_KEY = os.getenv(
    "TURNSTILE_SECRET_KEY", ""
).strip()

TEST_OTP_MODE = (
    os.getenv("TEST_OTP_MODE", "false").lower() == "true"
)

SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_EMAIL = os.getenv("SMTP_EMAIL", "").strip()

SMTP_APP_PASSWORD = os.getenv(
    "SMTP_APP_PASSWORD", ""
).replace(" ", "").strip()


# =====================================
# SESSION CONFIGURATION
# =====================================

SECRET_FILE = BASE_DIR / ".session_secret"

if os.getenv("SESSION_SECRET"):
    SESSION_SECRET = os.getenv("SESSION_SECRET")
else:
    if not SECRET_FILE.exists():
        SECRET_FILE.write_text(
            secrets.token_urlsafe(48),
            encoding="utf-8"
        )

    SESSION_SECRET = SECRET_FILE.read_text(
        encoding="utf-8"
    ).strip()

app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    session_cookie="cyberguard_session",
    max_age=60 * 60 * 24 * 30,
    same_site="lax",
    https_only=False
)

app.mount(
    "/static",
    StaticFiles(directory=BASE_DIR / "static"),
    name="static"
)


# =====================================
# DATABASE CONNECTION
# =====================================

def get_db():
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


# =====================================
# USER DATABASE INITIALIZATION
# =====================================

def initialize_database():

    with get_db() as connection:

        table = connection.execute(
            """
            SELECT name FROM sqlite_master
            WHERE type='table' AND name='users'
            """
        ).fetchone()

        if not table:

            connection.execute("""
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    full_name TEXT NOT NULL,
                    email TEXT UNIQUE,
                    mobile_number TEXT UNIQUE,
                    created_at TEXT NOT NULL
                )
            """)

            return

        columns = {
            row["name"]: row
            for row in connection.execute(
                "PRAGMA table_info(users)"
            ).fetchall()
        }

        mobile_is_required = (
            "mobile_number" in columns
            and columns["mobile_number"]["notnull"] == 1
        )

        if "email" not in columns or mobile_is_required:

            connection.execute(
                "ALTER TABLE users RENAME TO users_old_migration"
            )

            connection.execute("""
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    full_name TEXT NOT NULL,
                    email TEXT UNIQUE,
                    mobile_number TEXT UNIQUE,
                    created_at TEXT NOT NULL
                )
            """)

            old_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(users_old_migration)"
                ).fetchall()
            }

            if "mobile_number" in old_columns:

                connection.execute("""
                    INSERT INTO users (
                        id, full_name, mobile_number, created_at
                    )
                    SELECT
                        id, full_name, mobile_number, created_at
                    FROM users_old_migration
                """)

            else:

                connection.execute("""
                    INSERT INTO users (
                        id, full_name, created_at
                    )
                    SELECT
                        id, full_name, created_at
                    FROM users_old_migration
                """)

            connection.execute(
                "DROP TABLE users_old_migration"
            )


initialize_database()


# =====================================
# CHAT HISTORY DATABASE
# =====================================

def initialize_chat_database():

    with get_db() as connection:

        connection.execute("""
            CREATE TABLE IF NOT EXISTS chat_conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL DEFAULT 'New Chat',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (user_id)
                    REFERENCES users(id) ON DELETE CASCADE
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL,
                role TEXT NOT NULL
                    CHECK(role IN ('user', 'assistant')),
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (conversation_id)
                    REFERENCES chat_conversations(id)
                    ON DELETE CASCADE
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_chat_conversations_user
            ON chat_conversations(user_id, updated_at)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_chat_messages_conversation
            ON chat_messages(conversation_id, id)
        """)


initialize_chat_database()


# =====================================
# OTP STORAGE
# =====================================

otp_store = {}

OTP_EXPIRY_SECONDS = 300
OTP_RESEND_SECONDS = 60
MAX_OTP_ATTEMPTS = 5


# =====================================
# REQUEST MODELS
# =====================================

class SendOTPRequest(BaseModel):
    full_name: str
    email: str


class VerifyOTPRequest(BaseModel):
    email: str
    otp: str


class CaptchaLoginRequest(BaseModel):
    full_name: str
    email: str
    captcha_token: str


class ChatRequest(BaseModel):
    message: str
    conversation_id: int | None = None
    save_history: bool = True


class URLRequest(BaseModel):
    url: str


# =====================================
# EMAIL VALIDATION
# =====================================

def normalize_email(email):

    email = email.strip().lower()

    if len(email) > 254 or not re.fullmatch(
        r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+",
        email
    ):

        raise HTTPException(
            status_code=400,
            detail="Enter a valid email address."
        )

    return email


# =====================================
# SEND OTP EMAIL
# =====================================

def send_email_otp(email, otp):

    if not SMTP_EMAIL or not SMTP_APP_PASSWORD:
        raise RuntimeError(
            "SMTP email credentials are not configured."
        )

    message = EmailMessage()

    message["Subject"] = "CyberGuard AI - Email Verification"
    message["From"] = SMTP_EMAIL
    message["To"] = email

    message.set_content(
        f"""
Hello,

Your CyberGuard AI verification OTP is:

{otp}

This OTP is valid for 5 minutes.

Do not share this OTP with anyone.

CyberGuard AI Security Team
"""
    )

    with smtplib.SMTP(
        SMTP_HOST,
        SMTP_PORT,
        timeout=20
    ) as server:

        server.starttls()

        server.login(
            SMTP_EMAIL,
            SMTP_APP_PASSWORD
        )

        server.send_message(message)


# =====================================
# CAPTCHA VERIFICATION
# =====================================

def verify_turnstile_token(token, remote_ip=None):

    if not TURNSTILE_SECRET_KEY:

        raise HTTPException(
            status_code=500,
            detail="CAPTCHA secret key is not configured."
        )

    if not token or len(token) > 2048:

        raise HTTPException(
            status_code=400,
            detail="Please complete the CAPTCHA."
        )

    payload = {
        "secret": TURNSTILE_SECRET_KEY,
        "response": token
    }

    if remote_ip:
        payload["remoteip"] = remote_ip

    encoded_payload = urlencode(payload).encode("utf-8")

    request = URLRequestHTTP(
        "https://challenges.cloudflare.com/turnstile/v0/siteverify",
        data=encoded_payload,
        headers={
            "Content-Type": "application/x-www-form-urlencoded"
        },
        method="POST"
    )

    try:

        with urlopen(request, timeout=10) as response:

            result = json.loads(
                response.read().decode("utf-8")
            )

    except Exception:

        raise HTTPException(
            status_code=503,
            detail="CAPTCHA verification service is unavailable."
        )

    if not result.get("success"):

        raise HTTPException(
            status_code=400,
            detail="CAPTCHA verification failed. Please try again."
        )

    return True


# =====================================
# CREATE / UPDATE USER
# =====================================

def create_or_update_user(full_name, email):

    with get_db() as connection:

        connection.execute(
            """
            INSERT INTO users (
                full_name,
                email,
                mobile_number,
                created_at
            )
            VALUES (?, ?, NULL, ?)
            ON CONFLICT(email)
            DO UPDATE SET full_name = excluded.full_name
            """,
            (
                full_name,
                email,
                datetime.now().isoformat()
            )
        )

        user = connection.execute(
            """
            SELECT id, full_name, email
            FROM users
            WHERE email = ?
            """,
            (email,)
        ).fetchone()

    return user


# =====================================
# AUTHENTICATION CHECK
# =====================================

def require_login(request: Request):

    user = request.session.get("user")

    if not user:

        raise HTTPException(
            status_code=401,
            detail="Please login to use CyberGuard AI."
        )

    return user


# =====================================
# HOME PAGE
# =====================================

@app.get("/")
def home(request: Request):

    user = request.session.get("user")

    if user:

        return FileResponse(
            BASE_DIR / "templates" / "index.html"
        )

    return FileResponse(
        BASE_DIR / "templates" / "login.html"
    )


# =====================================
# HEALTH CHECK
# =====================================

@app.get("/health")
def health():

    return {
        "status": "healthy",
        "application": "CyberGuard AI",
        "version": "3.5.0"
    }


# =====================================
# CAPTCHA LOGIN
# =====================================

@app.post("/auth/login")
def captcha_login(
    data: CaptchaLoginRequest,
    request: Request
):

    full_name = data.full_name.strip()

    if len(full_name) < 2 or len(full_name) > 60:

        raise HTTPException(
            status_code=400,
            detail="Enter a name between 2 and 60 characters."
        )

    if not re.fullmatch(r"[A-Za-z .'-]+", full_name):

        raise HTTPException(
            status_code=400,
            detail="Please enter a valid name."
        )

    email = normalize_email(data.email)

    verify_turnstile_token(
        data.captcha_token,
        request.client.host if request.client else None
    )

    user = create_or_update_user(
        full_name,
        email
    )

    request.session.clear()

    request.session["user"] = {
        "id": user["id"],
        "full_name": user["full_name"],
        "email": user["email"]
    }

    return {
        "success": True,
        "message": "Login successful!",
        "user": {
            "full_name": user["full_name"],
            "email": user["email"]
        }
    }


# =====================================
# OTP AUTHENTICATION
# =====================================

@app.post("/auth/send-otp")
async def send_otp(data: SendOTPRequest):

    email = normalize_email(data.email)
    full_name = data.full_name.strip()

    if len(full_name) < 2 or len(full_name) > 60:

        raise HTTPException(
            status_code=400,
            detail="Enter a valid name."
        )

    if not re.fullmatch(r"[A-Za-z .'-]+", full_name):

        raise HTTPException(
            status_code=400,
            detail="Please enter a valid name."
        )

    now = datetime.utcnow()

    existing = otp_store.get(email)

    if existing:

        elapsed = (
            now - existing["created_at"]
        ).total_seconds()

        if elapsed < OTP_RESEND_SECONDS:

            raise HTTPException(
                status_code=429,
                detail="Please wait before requesting another OTP."
            )

    otp = str(secrets.randbelow(900000) + 100000)

    otp_store[email] = {
        "otp": otp,
        "full_name": full_name,
        "created_at": now,
        "expires": now + timedelta(seconds=OTP_EXPIRY_SECONDS),
        "attempts": 0
    }

    if TEST_OTP_MODE:

        return {
            "success": True,
            "message": "Test OTP generated.",
            "test_otp": otp
        }

    try:

        send_email_otp(email, otp)

    except Exception as e:

        print("OTP email error:", e)

        otp_store.pop(email, None)

        raise HTTPException(
            status_code=500,
            detail="Unable to send OTP. Please check SMTP configuration."
        )

    return {
        "success": True,
        "message": "OTP sent successfully."
    }


@app.post("/auth/verify-otp")
async def verify_otp(
    data: VerifyOTPRequest,
    request: Request
):

    email = normalize_email(data.email)
    entered_otp = str(data.otp).strip()

    stored = otp_store.get(email)

    if not stored:

        raise HTTPException(
            status_code=400,
            detail="OTP not found. Please request a new OTP."
        )

    if datetime.utcnow() > stored["expires"]:

        otp_store.pop(email, None)

        raise HTTPException(
            status_code=400,
            detail="OTP expired. Please request a new OTP."
        )

    if stored["attempts"] >= MAX_OTP_ATTEMPTS:

        otp_store.pop(email, None)

        raise HTTPException(
            status_code=429,
            detail="Maximum OTP attempts exceeded. Request a new OTP."
        )

    if not secrets.compare_digest(
        stored["otp"],
        entered_otp
    ):

        stored["attempts"] += 1

        raise HTTPException(
            status_code=400,
            detail="Invalid OTP. Please try again."
        )

    full_name = stored["full_name"]

    user = create_or_update_user(
        full_name,
        email
    )

    otp_store.pop(email, None)

    request.session.clear()

    request.session["user"] = {
        "id": user["id"],
        "full_name": user["full_name"],
        "email": user["email"]
    }

    return {
        "success": True,
        "message": "Login successful."
    }


# =====================================
# AUTHENTICATION STATUS
# =====================================

@app.get("/auth/me")
async def get_current_user(
    user=Depends(require_login)
):

    return {
        "authenticated": True,
        "user": user
    }


# =====================================
# LOGOUT
# =====================================

@app.post("/auth/logout")
async def logout(request: Request):

    request.session.clear()

    return {
        "success": True,
        "message": "Logged out successfully."
    }


# =====================================
# CHAT HISTORY APIs
# =====================================

@app.get("/chats")
async def get_chats(
    user=Depends(require_login)
):

    conn = get_db()

    try:

        chats = conn.execute(
            """
            SELECT
                id,
                title,
                created_at,
                updated_at
            FROM chat_conversations
            WHERE user_id = ?
            ORDER BY updated_at DESC
            """,
            (user["id"],)
        ).fetchall()

        return {
            "success": True,
            "chats": [
                dict(chat)
                for chat in chats
            ]
        }

    finally:
        conn.close()


@app.post("/chats")
async def create_chat(
    request: Request,
    user=Depends(require_login)
):

    data = await request.json()

    title = str(
        data.get("title", "New Chat")
    ).strip()

    if not title:
        title = "New Chat"

    now = datetime.utcnow().isoformat()

    conn = get_db()

    try:

        cursor = conn.execute(
            """
            INSERT INTO chat_conversations
            (user_id, title, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                user["id"],
                title,
                now,
                now
            )
        )

        conversation_id = cursor.lastrowid
        conn.commit()

        return {
            "success": True,
            "conversation_id": conversation_id,
            "title": title
        }

    finally:
        conn.close()


@app.get("/chats/{conversation_id}")
async def get_chat_messages(
    conversation_id: int,
    user=Depends(require_login)
):

    conn = get_db()

    try:

        conversation = conn.execute(
            """
            SELECT id, title
            FROM chat_conversations
            WHERE id = ? AND user_id = ?
            """,
            (
                conversation_id,
                user["id"]
            )
        ).fetchone()

        if not conversation:

            raise HTTPException(
                status_code=404,
                detail="Chat not found."
            )

        messages = conn.execute(
            """
            SELECT
                id,
                role,
                content,
                created_at
            FROM chat_messages
            WHERE conversation_id = ?
            ORDER BY id ASC
            """,
            (conversation_id,)
        ).fetchall()

        return {
            "success": True,
            "conversation": dict(conversation),
            "messages": [
                dict(message)
                for message in messages
            ]
        }

    finally:
        conn.close()


@app.delete("/chats/{conversation_id}")
async def delete_chat(
    conversation_id: int,
    user=Depends(require_login)
):

    conn = get_db()

    try:

        conversation = conn.execute(
            """
            SELECT id
            FROM chat_conversations
            WHERE id = ? AND user_id = ?
            """,
            (
                conversation_id,
                user["id"]
            )
        ).fetchone()

        if not conversation:

            raise HTTPException(
                status_code=404,
                detail="Chat not found."
            )

        conn.execute(
            """
            DELETE FROM chat_conversations
            WHERE id = ? AND user_id = ?
            """,
            (
                conversation_id,
                user["id"]
            )
        )

        conn.commit()

        return {
            "success": True,
            "message": "Chat deleted successfully."
        }

    finally:
        conn.close()


# =====================================
# AI CHATBOT - STREAMING RESPONSE
# =====================================

@app.post("/chat")
async def chat(
    data: ChatRequest,
    user=Depends(require_login)
):

    message = data.message.strip()

    if not message:
        raise HTTPException(
            status_code=400,
            detail="Message cannot be empty."
        )

    conversation_id = data.conversation_id

    conn = get_db()

    try:

        if not conversation_id:

            title = message[:40]
            now = datetime.utcnow().isoformat()

            cursor = conn.execute(
                """
                INSERT INTO chat_conversations
                (user_id, title, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    user["id"],
                    title,
                    now,
                    now
                )
            )

            conversation_id = cursor.lastrowid

        else:

            conversation = conn.execute(
                """
                SELECT id
                FROM chat_conversations
                WHERE id = ? AND user_id = ?
                """,
                (
                    conversation_id,
                    user["id"]
                )
            ).fetchone()

            if not conversation:

                raise HTTPException(
                    status_code=404,
                    detail="Conversation not found."
                )

        conn.execute(
            """
            INSERT INTO chat_messages
            (conversation_id, role, content, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                conversation_id,
                "user",
                message,
                datetime.utcnow().isoformat()
            )
        )

        conn.execute(
            """
            UPDATE chat_conversations
            SET updated_at = ?
            WHERE id = ?
            """,
            (
                datetime.utcnow().isoformat(),
                conversation_id
            )
        )

        history = conn.execute(
            """
            SELECT role, content
            FROM chat_messages
            WHERE conversation_id = ?
            ORDER BY id ASC
            """,
            (conversation_id,)
        ).fetchall()

        conn.commit()

    finally:
        conn.close()

    system_prompt = """
You are CyberGuard AI, an AI-powered cybersecurity assistant.

Your responsibilities:
- Explain cybersecurity concepts clearly.
- Help users understand phishing, malware, ransomware,
  password security, network security and online safety.
- Give practical defensive cybersecurity advice.
- Help students learn ethical hacking legally.
- Explain security tools and concepts for educational purposes.
- Analyze suspicious emails and explain phishing warning signs.
- Provide safe recommendations for suspicious messages.

Response style:
- Use simple and understandable language.
- Use headings when necessary.
- Use emojis and useful symbols.
- Use ➤ instead of star bullets.
- Keep answers organized and readable.
- Give examples when helpful.

Safety:
- Do not help users attack real systems.
- Do not provide instructions for stealing passwords,
  deploying malware or unauthorized access.
- Focus on ethical and defensive cybersecurity.
"""

    messages = [
        {
            "role": "system",
            "content": system_prompt
        }
    ]

    for item in history:

        messages.append({
            "role": item["role"],
            "content": item["content"]
        })

    async def generate_response():

        full_response = ""

        try:

            stream = ollama.chat(
                model="llama3.2:3b",
                messages=messages,
                stream=True
            )

            for chunk in stream:

                content = (
                    chunk.get("message", {})
                    .get("content", "")
                )

                if content:

                    full_response += content

                    yield json.dumps({
                        "type": "chunk",
                        "content": content
                    }) + "\n"

            # Save assistant response.
            if full_response:

                conn = get_db()

                try:

                    conn.execute(
                        """
                        INSERT INTO chat_messages
                        (conversation_id, role, content, created_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (
                            conversation_id,
                            "assistant",
                            full_response,
                            datetime.utcnow().isoformat()
                        )
                    )

                    conn.execute(
                        """
                        UPDATE chat_conversations
                        SET updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            datetime.utcnow().isoformat(),
                            conversation_id
                        )
                    )

                    conn.commit()

                finally:
                    conn.close()

            yield json.dumps({
                "type": "done",
                "conversation_id": conversation_id
            }) + "\n"

        except Exception as e:

            print("CyberGuard AI chat error:", e)

            yield json.dumps({
                "type": "error",
                "content": (
                    "AI response failed. Please check whether "
                    "Ollama is running and the model is available."
                )
            }) + "\n"

    return StreamingResponse(
        generate_response(),
        media_type="application/x-ndjson"
    )

# =====================================
# CHAT FILE UPLOAD - DOCUMENT ANALYSIS
# =====================================

@app.post("/chat-with-files")
async def chat_with_files(
    message: str = Form(default=""),
    conversation_id: int | None = Form(default=None),
    files: list[UploadFile] = File(default=[]),
    user=Depends(require_login)
):

    message = message.strip()

    if not message and not files:
        raise HTTPException(
            status_code=400,
            detail="Please enter a message or upload a file."
        )

    if len(files) > 5:
        raise HTTPException(
            status_code=400,
            detail="Maximum 5 files are allowed."
        )

    allowed_extensions = {
        "pdf", "txt", "docx", "csv",
        "py", "js", "html", "css",
        "java", "json", "png", "jpg",
        "jpeg", "webp"
    }

    extracted_text = []
    attachment_names = []

    for uploaded_file in files:

        filename = Path(uploaded_file.filename or "file").name
        extension = Path(filename).suffix.lower().lstrip(".")

        if extension not in allowed_extensions:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type: {filename}"
            )

        content = await uploaded_file.read()

        if len(content) > 10 * 1024 * 1024:
            raise HTTPException(
                status_code=400,
                detail=f"{filename} exceeds the 10 MB limit."
            )

        attachment_names.append(filename)

        try:

            if extension in {
                "txt", "csv", "py", "js",
                "html", "css", "java", "json"
            }:

                text_content = content.decode(
                    "utf-8",
                    errors="replace"
                )

            elif extension == "pdf":

                from pypdf import PdfReader

                reader = PdfReader(BytesIO(content))

                text_content = "\n".join(
                    page.extract_text() or ""
                    for page in reader.pages
                )

            elif extension == "docx":

                from docx import Document

                document = Document(BytesIO(content))

                text_content = "\n".join(
                    paragraph.text
                    for paragraph in document.paragraphs
                )

            else:
                # Current Llama 3.2 3B model is text-only.
                extracted_text.append(
                    f"[Image attached: {filename}. "
                    "This model cannot inspect image contents.]"
                )
                continue

            extracted_text.append(
                f"\n--- FILE: {filename} ---\n"
                + text_content[:20000]
            )

        except Exception as error:

            raise HTTPException(
                status_code=400,
                detail=f"Could not read {filename}: {str(error)}"
            )

    attachment_text = "\n".join(extracted_text)

    combined_message = (
        message
        + "\n\nAttached files:\n"
        + ", ".join(attachment_names)
        + "\n\nExtracted file contents:\n"
        + attachment_text
    )

    combined_message = combined_message[:50000]

    conn = get_db()

    try:

        if not conversation_id:

            title = (
                message[:40]
                if message
                else "File Analysis"
            )

            now = datetime.utcnow().isoformat()

            cursor = conn.execute(
                """
                INSERT INTO chat_conversations
                (user_id, title, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (user["id"], title, now, now)
            )

            conversation_id = cursor.lastrowid

        else:

            conversation = conn.execute(
                """
                SELECT id
                FROM chat_conversations
                WHERE id = ? AND user_id = ?
                """,
                (conversation_id, user["id"])
            ).fetchone()

            if not conversation:
                raise HTTPException(
                    status_code=404,
                    detail="Conversation not found."
                )

        conn.execute(
            """
            INSERT INTO chat_messages
            (conversation_id, role, content, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                conversation_id,
                "user",
                combined_message,
                datetime.utcnow().isoformat()
            )
        )

        history = conn.execute(
            """
            SELECT role, content
            FROM chat_messages
            WHERE conversation_id = ?
            ORDER BY id ASC
            """,
            (conversation_id,)
        ).fetchall()

        conn.commit()

    finally:
        conn.close()

    system_prompt = """
You are CyberGuard AI, a helpful cybersecurity assistant.

Analyze the uploaded document or code when provided.
Explain the contents in simple language.
For code, identify errors and suggest improvements.
For cybersecurity files, focus on defensive and educational analysis.
Never execute uploaded files.
If an image is attached, explain that image analysis is unavailable
with the current text-only model.
Use clear headings and ➤ symbols.
"""

    messages = [
        {
            "role": "system",
            "content": system_prompt
        }
    ]

    for item in history:
        messages.append({
            "role": item["role"],
            "content": item["content"]
        })

    async def generate_response():

        full_response = ""

        try:

            stream = ollama.chat(
                model="llama3.2:3b",
                messages=messages,
                stream=True
            )

            for chunk in stream:

                content = (
                    chunk.get("message", {})
                    .get("content", "")
                )

                if content:

                    full_response += content

                    yield json.dumps({
                        "type": "chunk",
                        "content": content
                    }) + "\n"

            if full_response:

                conn = get_db()

                try:

                    conn.execute(
                        """
                        INSERT INTO chat_messages
                        (conversation_id, role, content, created_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (
                            conversation_id,
                            "assistant",
                            full_response,
                            datetime.utcnow().isoformat()
                        )
                    )

                    conn.execute(
                        """
                        UPDATE chat_conversations
                        SET updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            datetime.utcnow().isoformat(),
                            conversation_id
                        )
                    )

                    conn.commit()

                finally:
                    conn.close()

            yield json.dumps({
                "type": "done",
                "conversation_id": conversation_id
            }) + "\n"

        except Exception as error:

            print("CyberGuard AI file upload error:", error)

            yield json.dumps({
                "type": "error",
                "content": "File analysis failed. Please check Ollama."
            }) + "\n"

    return StreamingResponse(
        generate_response(),
        media_type="application/x-ndjson",
        headers={
            "X-Conversation-ID": str(conversation_id)
        }
    )



# =====================================
# URL SECURITY CHECKER
# =====================================

@app.post("/check-url")
async def check_url(
    data: URLRequest,
    user=Depends(require_login)
):

    url = data.url.strip()

    if not url:

        raise HTTPException(
            status_code=400,
            detail="Please enter a URL."
        )

    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    parsed = urlparse(url)

    if not parsed.hostname:

        raise HTTPException(
            status_code=400,
            detail="Invalid URL."
        )

    try:
        parsed_port = parsed.port
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Invalid URL port."
        )

    risk_score = 0
    findings = []

    # HTTPS check.
    if parsed.scheme != "https":

        risk_score += 20

        findings.append(
            "URL does not use HTTPS encryption."
        )

    # Suspicious keywords.
    suspicious_keywords = [
        "login",
        "verify",
        "account",
        "update",
        "password",
        "banking",
        "secure",
        "free",
        "claim",
        "gift"
    ]

    found_keywords = [
        word
        for word in suspicious_keywords
        if word in url.lower()
    ]

    if found_keywords:

        risk_score += 20

        findings.append(
            "Suspicious keywords found: "
            + ", ".join(found_keywords)
        )

    # IP address instead of domain.
    try:

        ipaddress.ip_address(parsed.hostname)

        risk_score += 30

        findings.append(
            "Website uses an IP address instead of a domain name."
        )

    except ValueError:
        pass

    # URL contains @ symbol.
    if "@" in url:

        risk_score += 25

        findings.append(
            "URL contains an unusual @ symbol."
        )

    # Excessive subdomains.
    if parsed.hostname.count(".") >= 4:

        risk_score += 15

        findings.append(
            "URL contains multiple subdomains."
        )

    # Unusual port.
    if parsed_port and parsed_port not in (80, 443):

        risk_score += 10

        findings.append(
            "URL uses a non-standard network port."
        )

    risk_score = min(risk_score, 100)

    if risk_score <= 20:
        risk_level = "Low"

    elif risk_score <= 50:
        risk_level = "Medium"

    else:
        risk_level = "High"

    if not findings:

        findings.append(
            "No major suspicious patterns detected."
        )

    if risk_level == "Low":

        recommendation = (
            "No major suspicious patterns detected. "
            "Still verify the website before entering personal information."
        )

    elif risk_level == "Medium":

        recommendation = (
            "Be careful. Check the website address and "
            "its authenticity before proceeding."
        )

    else:

        recommendation = (
            "Avoid opening this website or entering personal information. "
            "It contains multiple suspicious patterns."
        )

    return {
        "success": True,
        "url": url,
        "risk_score": risk_score,
        "risk_level": risk_level,
        "findings": findings,
        "recommendation": recommendation,
        "note": (
            "This is a basic pattern-based security check. "
            "It cannot guarantee that a website is safe or malicious."
        )
    }
@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "application": "CyberGuard AI",
        "version": "3.5.0"
    }

# =====================================
# CHATGPT STYLE FILE UPLOAD ENDPOINT
# =====================================

@app.post("/chat-with-files")
async def chat_with_files(
    message: str = Form(""),
    conversation_id: int | None = Form(None),
    files: list[UploadFile] = File(default=[]),
    user=Depends(require_login)
):

    message = message.strip()

    if not message and not files:
        raise HTTPException(400, "Message or file required.")

    if len(files) > 5:
        raise HTTPException(400, "Maximum 5 files allowed.")

    allowed = {
        "pdf", "txt", "docx", "csv",
        "py", "js", "html", "css",
        "java", "json", "png", "jpg",
        "jpeg", "webp"
    }

    extracted = []
    filenames = []

    for uploaded in files:

        filename = Path(uploaded.filename or "file").name
        ext = Path(filename).suffix.lower().lstrip(".")

        if ext not in allowed:
            raise HTTPException(400, f"Unsupported file: {filename}")

        content = await uploaded.read()

        if len(content) > 10 * 1024 * 1024:
            raise HTTPException(400, f"{filename} exceeds 10 MB.")

        filenames.append(filename)

        try:

            if ext in {
                "txt", "csv", "py", "js",
                "html", "css", "java", "json"
            }:
                text_content = content.decode("utf-8", errors="replace")

            elif ext == "pdf":
                from pypdf import PdfReader
                reader = PdfReader(BytesIO(content))
                text_content = "\n".join(
                    page.extract_text() or ""
                    for page in reader.pages
                )

            elif ext == "docx":
                from docx import Document
                document = Document(BytesIO(content))
                text_content = "\n".join(
                    paragraph.text
                    for paragraph in document.paragraphs
                )

            else:
                text_content = (
                    "[Image attached. Current Llama 3.2 text-only "
                    "model cannot analyze image contents.]"
                )

            extracted.append(
                f"\n--- {filename} ---\n{text_content[:20000]}"
            )

        except Exception as error:
            raise HTTPException(
                400,
                f"Could not read {filename}: {str(error)}"
            )

    combined = (
        message
        + "\n\nAttached files: "
        + ", ".join(filenames)
        + "\n\nFile contents:\n"
        + "\n".join(extracted)
    )[:50000]

    conn = get_db()

    try:

        if not conversation_id:

            now = datetime.utcnow().isoformat()

            cursor = conn.execute(
                """
                INSERT INTO chat_conversations
                (user_id, title, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (user["id"], (message or "File Analysis")[:40], now, now)
            )

            conversation_id = cursor.lastrowid

        else:

            existing = conn.execute(
                """
                SELECT id FROM chat_conversations
                WHERE id = ? AND user_id = ?
                """,
                (conversation_id, user["id"])
            ).fetchone()

            if not existing:
                raise HTTPException(404, "Conversation not found.")

        conn.execute(
            """
            INSERT INTO chat_messages
            (conversation_id, role, content, created_at)
            VALUES (?, 'user', ?, ?)
            """,
            (conversation_id, combined, datetime.utcnow().isoformat())
        )

        history = conn.execute(
            """
            SELECT role, content FROM chat_messages
            WHERE conversation_id = ?
            ORDER BY id ASC
            """,
            (conversation_id,)
        ).fetchall()

        conn.commit()

    finally:
        conn.close()

    messages = [
        {
            "role": "system",
            "content": (
                "You are CyberGuard AI. Analyze uploaded documents "
                "and code safely. Explain in simple language. "
                "Use headings and ➤ bullet points. Never execute files."
            )
        }
    ]

    messages.extend([
        {"role": row["role"], "content": row["content"]}
        for row in history
    ])

    async def generate():

        answer = ""

        try:

            stream = ollama.chat(
                model="llama3.2:3b",
                messages=messages,
                stream=True
            )

            for chunk in stream:

                content = chunk.get("message", {}).get("content", "")

                if content:
                    answer += content
                    yield json.dumps({
                        "type": "chunk",
                        "content": content
                    }) + "\n"

            if answer:

                conn = get_db()

                try:
                    conn.execute(
                        """
                        INSERT INTO chat_messages
                        (conversation_id, role, content, created_at)
                        VALUES (?, 'assistant', ?, ?)
                        """,
                        (
                            conversation_id,
                            answer,
                            datetime.utcnow().isoformat()
                        )
                    )

                    conn.commit()

                finally:
                    conn.close()

            yield json.dumps({
                "type": "done",
                "conversation_id": conversation_id
            }) + "\n"

        except Exception as error:

            print("Upload chat error:", error)

            yield json.dumps({
                "type": "error",
                "content": "AI file analysis failed."
            }) + "\n"

    return StreamingResponse(
        generate(),
        media_type="application/x-ndjson",
        headers={"X-Conversation-ID": str(conversation_id)}
    )
