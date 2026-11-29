import base64
import html
import json
import re
from datetime import datetime
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from modules.ai_engine import get_ai_response
from modules.chat_memory import (
    initialize_memory,
    add_message,
    get_chat_history,
    clear_chat,
)
from modules.document_chat import (
    extract_document_text,
    create_document_prompt,
)
from modules.general_chat import get_general_response


# ============================================================
# 1. PAGE CONFIGURATION & INITIALIZATION
# ============================================================

st.set_page_config(
    page_title="Milo | Your Smart AI Assistant",
    page_icon="✦",
    layout="wide",
    initial_sidebar_state="collapsed",
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

initialize_memory()

# Session state defaults (strictly isolated from backend memory keys)
st.session_state.setdefault("show_onboarding", True)
st.session_state.setdefault("user_name", "")
st.session_state.setdefault("chat_mode", "General Chat")
st.session_state.setdefault("view_mode", "chat")  # "chat" | "voice"
st.session_state.setdefault("show_doc_drawer", False)
st.session_state.setdefault("pending_prompt", None)
st.session_state.setdefault("voice_draft", "")
st.session_state.setdefault("voice_status", "Ready — click Start Listening to speak")
st.session_state.setdefault("speak_text_queue", None)
st.session_state.setdefault("speak_msg_index", None)
st.session_state.setdefault("session_threads", [])
st.session_state.setdefault("active_thread_title", "Current Session")

# User & Voice Settings — Default to Text Read Mode (no auto-talking!)
st.session_state.setdefault("theme_accent", "Milo Pastel Lavender")
st.session_state.setdefault("voice_enabled", True)
st.session_state.setdefault("voice_auto_speak", False)  # False = Text Read, True = Voice Sunna
st.session_state.setdefault("voice_rate", 1.0)
st.session_state.setdefault("voice_lang", "en-US")
st.session_state.setdefault("voice_gender_pref", "Auto / Default")

ACCENT_PRESETS = {
    "Milo Pastel Lavender": {
        "primary": "#8B5CF6",
        "secondary": "#A78BFA",
        "peach": "#FCE7D8",
        "lavender": "#E5D4FA",
        "glow_p": "rgba(167, 139, 250, 0.28)",
        "glow_b": "rgba(252, 231, 216, 0.45)",
    },
    "Soft Peach & Rose": {
        "primary": "#EC4899",
        "secondary": "#F472B6",
        "peach": "#FFE4E6",
        "lavender": "#F3E8FF",
        "glow_p": "rgba(244, 114, 182, 0.24)",
        "glow_b": "rgba(255, 228, 230, 0.45)",
    },
    "Sky Mist & Lilac": {
        "primary": "#6366F1",
        "secondary": "#38BDF8",
        "peach": "#E0F2FE",
        "lavender": "#EDE9FE",
        "glow_p": "rgba(99, 102, 241, 0.24)",
        "glow_b": "rgba(224, 242, 254, 0.45)",
    },
}

LANG_OPTIONS = {
    "English (US)": "en-US",
    "English (India)": "en-IN",
    "English (UK)": "en-GB",
    "Hindi (India)": "hi-IN",
    "Spanish (ES)": "es-ES",
    "French (FR)": "fr-FR",
    "German (DE)": "de-DE",
    "Japanese (JP)": "ja-JP",
}


# ============================================================
# 2. BACKEND EXECUTION BRIDGE (EXISTING MODULES UNCHANGED)
# ============================================================

def clean_markdown_for_speech(text: str) -> str:
    """Strip heavy markdown symbols so Web Speech TTS reads naturally."""
    cleaned = re.sub(r"```[\s\S]*?```", " Code snippet omitted. ", text)
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    cleaned = re.sub(r"[#*_~>|\[\]]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:2400]


def archive_current_session_if_needed():
    history = get_chat_history(limit=100)
    if not history:
        return
    first_user = next((m.get("content", "") for m in history if m.get("role") == "user"), "")
    title = (first_user[:36] + "...") if len(first_user) > 36 else (first_user or "Session")
    st.session_state.session_threads.insert(
        0,
        {
            "title": title,
            "mode": st.session_state.chat_mode,
            "count": len(history),
            "time": datetime.now().strftime("%I:%M %p"),
            "messages": list(history),
        },
    )
    st.session_state.session_threads = st.session_state.session_threads[:12]


def execute_milo_query(question: str):
    """Routes user query to existing general_chat or document_chat modules."""
    question = (question or "").strip()
    if not question:
        return

    with st.spinner("Milo is thinking..."):
        try:
            if st.session_state.chat_mode == "Document Chat":
                document_text = st.session_state.get("document_text", "")
                if not document_text:
                    answer = (
                        "Document Chat is active, but no file is loaded yet. "
                        "Tap the **＋** icon inside the input bar to upload a **PDF** or **PPTX** file."
                    )
                else:
                    recent_history = get_chat_history(limit=10)
                    prompt = create_document_prompt(
                        document_text,
                        question,
                        recent_history,
                    )
                    answer = get_ai_response(prompt)
            else:
                answer = get_general_response(question)

            add_message("user", question)
            add_message("assistant", str(answer))

            # Speak automatically ONLY when user selected "Voice Sunna" mode
            if st.session_state.voice_enabled and st.session_state.voice_auto_speak:
                st.session_state.speak_text_queue = clean_markdown_for_speech(str(answer))
                st.session_state.speak_msg_index = len(get_chat_history(limit=200)) - 1
            else:
                st.session_state.speak_text_queue = None

        except Exception as exc:
            err_msg = (
                f"I ran into an issue connecting to the AI engine: `{exc}`. "
                "Please verify your `GROQ_API_KEY` in `.streamlit/secrets.toml` or environment variables and try again."
            )
            add_message("user", question)
            add_message("assistant", err_msg)


def regenerate_last_response():
    """Removes the last assistant reply and re-runs the preceding user prompt."""
    history = get_chat_history(limit=200)
    if not history:
        return

    last_user_prompt = None
    trimmed = list(history)
    if trimmed and trimmed[-1].get("role") == "assistant":
        trimmed.pop()
    if trimmed and trimmed[-1].get("role") == "user":
        last_user_prompt = trimmed[-1].get("content", "")
        trimmed.pop()

    if not last_user_prompt:
        return

    clear_chat()
    for msg in trimmed:
        add_message(msg.get("role", "user"), msg.get("content", ""))

    execute_milo_query(last_user_prompt)


# ============================================================
# 3. MILO PASTEL LAVENDER & PEACH GLASS DESIGN SYSTEM (CSS)
# ============================================================

palette = ACCENT_PRESETS.get(st.session_state.theme_accent, ACCENT_PRESETS["Milo Pastel Lavender"])

st.html(f"""
<style>
@import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&family=Inter:wght@400;500;600;700&display=swap');

:root {{
    --bg-lavender: {palette["lavender"]};
    --bg-peach: {palette["peach"]};
    --accent-primary: {palette["primary"]};
    --accent-secondary: {palette["secondary"]};
    --glow-primary: {palette["glow_p"]};
    --glow-peach: {palette["glow_b"]};
    --text-main: #18181B;
    --text-muted: #6B7280;
    --glass-card: rgba(255, 255, 255, 0.78);
    --glass-card-hover: rgba(255, 255, 255, 0.96);
    --border-soft: rgba(255, 255, 255, 0.92);
}}

html, body, [class*="css"] {{
    font-family: 'Plus Jakarta Sans', 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
    color: var(--text-main);
}}

/* Full viewport pastel canvas */
html, body, .stApp, [data-testid="stAppViewContainer"], [data-testid="stMain"] {{
    background:
        radial-gradient(circle at 20% 18%, var(--bg-lavender) 0%, transparent 52%),
        radial-gradient(circle at 82% 78%, var(--bg-peach) 0%, transparent 58%),
        linear-gradient(155deg, #EDE3FB 0%, #F7F4FC 48%, #FBF1EA 100%) !important;
    background-attachment: fixed !important;
    min-height: 100vh !important;
    overflow-x: hidden;
}}

/* Eliminate Streamlit's dark bottom bar container */
[data-testid="stBottom"],
[data-testid="stBottom"] > div,
[data-testid="stBottomBlockContainer"],
.stChatFloatingInputContainer {{
    background: transparent !important;
    background-color: transparent !important;
    box-shadow: none !important;
    border: none !important;
}}

#MainMenu, footer {{
    visibility: hidden;
}}

header[data-testid="stHeader"] {{
    background: rgba(247, 244, 252, 0.45) !important;
    backdrop-filter: blur(14px);
    -webkit-backdrop-filter: blur(14px);
    border-bottom: 1px solid rgba(139, 92, 246, 0.08);
}}

.main .block-container {{
    max-width: 780px;
    padding-top: 1.4rem;
    padding-bottom: 3.5rem;
    position: relative;
    z-index: 2;
}}

/* ============================================================
   TRANSLUCENT LIGHT GLASS SIDEBAR
   ============================================================ */
section[data-testid="stSidebar"] {{
    background: rgba(255, 255, 255, 0.84) !important;
    backdrop-filter: blur(24px) !important;
    -webkit-backdrop-filter: blur(24px) !important;
    border-right: 1px solid rgba(139, 92, 246, 0.12) !important;
}}

section[data-testid="stSidebar"] * {{
    color: #18181B;
}}

section[data-testid="stSidebar"] hr {{
    border-color: rgba(139, 92, 246, 0.12);
    margin: 0.85rem 0;
}}

.milo-brand-header {{
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 4px 2px 10px 2px;
}}

.milo-brand-orb-mini {{
    width: 30px;
    height: 30px;
    border-radius: 50%;
    background: radial-gradient(circle at 30% 30%, #FFFFFF 0%, #C4B5FD 45%, #8B5CF6 90%);
    box-shadow: 0 4px 14px rgba(139, 92, 246, 0.35);
    flex-shrink: 0;
}}

.milo-brand-name {{
    font-weight: 800;
    font-size: 20px;
    letter-spacing: -0.4px;
    color: #18181B;
}}

.milo-brand-badge {{
    font-size: 10px;
    font-weight: 700;
    padding: 2px 8px;
    border-radius: 999px;
    background: #18181B;
    color: #FFFFFF;
}}

.milo-sidebar-label {{
    font-size: 10.5px;
    font-weight: 700;
    letter-spacing: 1.4px;
    color: #6B7280;
    text-transform: uppercase;
    margin: 10px 0 6px 0;
}}

.milo-history-pill {{
    background: rgba(255, 255, 255, 0.88);
    border: 1px solid rgba(139, 92, 246, 0.22);
    border-radius: 14px;
    padding: 9px 12px;
    margin-bottom: 6px;
    font-size: 13px;
    font-weight: 600;
    color: #18181B;
    box-shadow: 0 4px 12px rgba(139, 92, 246, 0.05);
}}

.milo-history-meta {{
    font-size: 11px;
    font-weight: 500;
    color: #6B7280;
    margin-top: 2px;
}}

/* ============================================================
   SCREEN 2: IRIDESCENT PEARL ORB & GREETING
   ============================================================ */
.milo-brand-chip {{
    display: inline-flex;
    align-items: center;
    gap: 8px;
    background: rgba(255, 255, 255, 0.82);
    border: 1px solid #FFFFFF;
    border-radius: 999px;
    padding: 7px 16px;
    font-size: 13px;
    font-weight: 700;
    color: #18181B;
    box-shadow: 0 6px 18px rgba(139, 92, 246, 0.08);
}}

.milo-welcome-wrap {{
    text-align: center;
    padding: 0.3rem 0 1.1rem 0;
    animation: fadeSlideUp 0.55s cubic-bezier(0.16, 1, 0.3, 1) both;
}}

.milo-pearl-orb {{
    width: 108px;
    height: 108px;
    margin: 0 auto 16px auto;
    border-radius: 50%;
    background:
        radial-gradient(circle at 28% 25%, rgba(255, 255, 255, 0.95) 0%, rgba(255, 255, 255, 0.15) 28%, transparent 55%),
        radial-gradient(circle at 75% 30%, #F9A8D4 0%, transparent 52%),
        radial-gradient(circle at 30% 75%, #93C5FD 0%, transparent 55%),
        radial-gradient(circle at 65% 78%, #C4B5FD 0%, #A78BFA 100%);
    box-shadow:
        0 18px 40px rgba(167, 139, 250, 0.35),
        inset -8px -10px 22px rgba(139, 92, 246, 0.32),
        inset 6px 6px 16px rgba(255, 255, 255, 0.9);
    animation: orbFloat 4.5s ease-in-out infinite;
}}

.milo-hello-title {{
    font-size: clamp(28px, 4.2vw, 36px);
    font-weight: 700;
    letter-spacing: -0.7px;
    color: #9370DB;
    margin: 0 0 4px 0;
    line-height: 1.2;
}}

.milo-hello-sub {{
    font-size: clamp(20px, 3vw, 24px);
    font-weight: 500;
    color: #18181B;
    margin: 0 0 14px 0;
    letter-spacing: -0.4px;
}}

/* ============================================================
   FROSTED WHITE 2x2 ACTION CARDS
   ============================================================ */
.milo-grid-card {{
    background: var(--glass-card);
    border: 1.5px solid var(--border-soft);
    border-radius: 24px;
    padding: 18px 20px 14px 20px;
    backdrop-filter: blur(18px);
    -webkit-backdrop-filter: blur(18px);
    box-shadow: 0 10px 28px rgba(139, 92, 246, 0.06);
    transition: all 0.24s ease;
    margin-bottom: 6px;
}}

.milo-grid-card:hover {{
    background: var(--glass-card-hover);
    transform: translateY(-2px);
    box-shadow: 0 14px 32px rgba(139, 92, 246, 0.13);
}}

.milo-gc-header {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 14px;
}}

.milo-gc-icon {{
    width: 36px;
    height: 36px;
    border-radius: 50%;
    background: #F5F3FF;
    border: 1px solid rgba(139, 92, 246, 0.16);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-size: 16px;
    color: #5B21B6;
}}

.milo-gc-arrow {{
    font-size: 16px;
    font-weight: 600;
    color: #374151;
}}

.milo-gc-title {{
    font-size: 15.5px;
    font-weight: 700;
    color: #18181B;
    margin-bottom: 4px;
}}

.milo-gc-desc {{
    font-size: 12.5px;
    color: #6B7280;
    line-height: 1.45;
    min-height: 36px;
}}

/* ============================================================
   BUTTONS (PILL & GLASS STYLING)
   ============================================================ */
.stButton > button {{
    background: rgba(255, 255, 255, 0.90);
    color: #18181B;
    border: 1.5px solid #FFFFFF;
    border-radius: 999px;
    padding: 8px 16px;
    font-size: 13px;
    font-weight: 600;
    box-shadow: 0 6px 18px rgba(139, 92, 246, 0.08);
    transition: all 0.22s ease;
}}

.stButton > button:hover {{
    background: #FFFFFF;
    border-color: #8B5CF6;
    color: #6D28D9;
    transform: translateY(-1px);
    box-shadow: 0 10px 24px rgba(139, 92, 246, 0.16);
}}

.stButton > button[kind="primary"] {{
    background: linear-gradient(135deg, #8B5CF6, #7C3AED);
    border: none;
    color: #FFFFFF;
    box-shadow: 0 10px 24px rgba(139, 92, 246, 0.28);
}}

.stButton > button[kind="primary"]:hover {{
    filter: brightness(1.06);
    color: #FFFFFF;
}}

/* ============================================================
   TOP CONTEXT BAR & CONVERSATION STREAM
   ============================================================ */
.milo-context-bar {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    background: rgba(255, 255, 255, 0.80);
    border: 1px solid #FFFFFF;
    border-radius: 999px;
    padding: 8px 18px;
    margin-bottom: 14px;
    backdrop-filter: blur(16px);
    box-shadow: 0 8px 24px rgba(139, 92, 246, 0.06);
}}

.milo-ctx-left {{
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
}}

.milo-ctx-mode {{
    font-size: 11.5px;
    font-weight: 700;
    padding: 4px 12px;
    border-radius: 999px;
    background: #F3E8FF;
    color: #6D28D9;
}}

.milo-ctx-doc {{
    font-size: 12px;
    font-weight: 600;
    color: #0369A1;
    background: #E0F2FE;
    padding: 3px 11px;
    border-radius: 999px;
}}

div[data-testid="stChatMessage"] {{
    background: rgba(255, 255, 255, 0.84) !important;
    border: 1.5px solid #FFFFFF !important;
    border-radius: 22px !important;
    padding: 14px 18px !important;
    margin-bottom: 12px !important;
    backdrop-filter: blur(16px);
    box-shadow: 0 8px 24px rgba(139, 92, 246, 0.06);
    animation: fadeSlideUp 0.3s ease both;
}}

div[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]),
div[data-testid="stChatMessage"]:has([aria-label*="user"]) {{
    background: linear-gradient(135deg, rgba(237, 233, 254, 0.94), rgba(252, 231, 243, 0.9)) !important;
    border: 1.5px solid #FFFFFF !important;
}}

div[data-testid="stChatMessage"] p,
div[data-testid="stChatMessage"] li {{
    color: #18181B !important;
    font-size: 15px !important;
    line-height: 1.65 !important;
}}

div[data-testid="stChatMessage"] pre {{
    background: #F8FAFC !important;
    border: 1px solid #E2E8F0 !important;
    border-radius: 14px !important;
}}

/* ============================================================
   SINGLE UNIFIED WHITE PILL COMPOSER (MATCHING REFERENCE)
   [ + | Ask Milo anything... | Voice/Text Toggle | Mic | Blue Orb ]
   ============================================================ */
div[data-testid="stHorizontalBlock"]:has(div[data-testid="stChatInput"]) {{
    background: #FFFFFF !important;
    border: 1px solid rgba(226, 232, 240, 0.95) !important;
    border-radius: 999px !important;
    padding: 5px 7px 5px 8px !important;
    box-shadow: 0 8px 28px rgba(139, 92, 246, 0.11), 0 2px 6px rgba(0, 0, 0, 0.04) !important;
    align-items: center !important;
    gap: 4px !important;
    margin-top: 8px !important;
}}

div[data-testid="stHorizontalBlock"]:has(div[data-testid="stChatInput"]) > div[data-testid="column"] {{
    display: flex !important;
    align-items: center !important;
    justify-content: center !important;
}}

/* Strip outer border/shadow from stChatInput so it merges seamlessly into the white pill */
div[data-testid="stHorizontalBlock"]:has(div[data-testid="stChatInput"]) div[data-testid="stChatInput"] {{
    background: transparent !important;
    padding: 0 !important;
}}

div[data-testid="stHorizontalBlock"]:has(div[data-testid="stChatInput"]) div[data-testid="stChatInput"] > div {{
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    padding-left: 2px !important;
    min-height: 40px !important;
}}

div[data-testid="stHorizontalBlock"]:has(div[data-testid="stChatInput"]) div[data-testid="stChatInput"] textarea {{
    color: #18181B !important;
    font-size: 15px !important;
    padding-top: 8px !important;
}}

div[data-testid="stHorizontalBlock"]:has(div[data-testid="stChatInput"]) div[data-testid="stChatInput"] textarea::placeholder {{
    color: #9CA3AF !important;
}}

/* Subtle send arrow inside chat input */
div[data-testid="stHorizontalBlock"]:has(div[data-testid="stChatInput"]) div[data-testid="stChatInput"] button {{
    background: #F3F4F6 !important;
    color: #4B5563 !important;
    border-radius: 50% !important;
    width: 34px !important;
    height: 34px !important;
}}

/* Icon & pill buttons inside the unified composer bar */
div[data-testid="stHorizontalBlock"]:has(div[data-testid="stChatInput"]) .stButton > button {{
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    color: #374151 !important;
    border-radius: 999px !important;
    padding: 6px 10px !important;
    min-height: 38px !important;
    font-size: 14px !important;
    font-weight: 500 !important;
}}

div[data-testid="stHorizontalBlock"]:has(div[data-testid="stChatInput"]) .stButton > button:hover {{
    background: #F3F4F6 !important;
    color: #18181B !important;
    transform: none !important;
}}

/* Blue circular Voice Waveform button on far right (matching reference) */
div[data-testid="stHorizontalBlock"]:has(div[data-testid="stChatInput"]) .stButton > button[kind="primary"] {{
    background: #2563EB !important;
    color: #FFFFFF !important;
    width: 40px !important;
    height: 40px !important;
    min-width: 40px !important;
    padding: 0 !important;
    border-radius: 50% !important;
    box-shadow: 0 4px 12px rgba(37, 99, 235, 0.32) !important;
    font-size: 16px !important;
}}

div[data-testid="stHorizontalBlock"]:has(div[data-testid="stChatInput"]) .stButton > button[kind="primary"]:hover {{
    background: #1D4ED8 !important;
}}

[data-testid="stFileUploader"] {{
    background: rgba(255, 255, 255, 0.78);
    border: 1.5px dashed #C4B5FD;
    border-radius: 20px;
    padding: 10px 14px;
}}

@keyframes orbFloat {{
    0%, 100% {{ transform: translateY(0px); }}
    50% {{ transform: translateY(-7px); }}
}}

@keyframes fadeSlideUp {{
    from {{ opacity: 0; transform: translateY(12px); }}
    to {{ opacity: 1; transform: translateY(0); }}
}}
</style>
""")


# ============================================================
# 4. INTERACTIVE EXPRESSIVE ROBOT (SCREEN 1) & VOICE ENGINE
# ============================================================

def render_expressive_onboarding_robot():
    """Renders Screen 1 'Meet Milo' with animated expressions — speaks ONLY when user taps button."""
    voice_enabled_js = "true" if st.session_state.voice_enabled else "false"
    lang_js = json.dumps(st.session_state.voice_lang)
    rate_js = float(st.session_state.voice_rate)

    components.html(
        f"""
        <!DOCTYPE html>
        <html>
        <head>
        <style>
            @import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap');
            * {{ box-sizing: border-box; margin: 0; padding: 0; }}
            body {{
                background: transparent;
                font-family: 'Plus Jakarta Sans', sans-serif;
                color: #18181B;
                display: flex;
                justify-content: center;
                padding: 4px 0 8px 0;
            }}
            .milo-onboard-card {{
                background: linear-gradient(165deg, rgba(235, 222, 252, 0.88) 0%, rgba(255, 255, 255, 0.85) 52%, rgba(253, 236, 224, 0.88) 100%);
                border: 1.5px solid rgba(255, 255, 255, 0.96);
                border-radius: 36px;
                padding: 32px 30px 26px 30px;
                box-shadow: 0 24px 55px rgba(139, 92, 246, 0.14);
                width: 100%;
                max-width: 450px;
                position: relative;
            }}
            .title-row {{
                display: flex;
                align-items: center;
                gap: 12px;
                font-size: 33px;
                font-weight: 700;
                letter-spacing: -0.8px;
                color: #18181B;
                line-height: 1.15;
            }}
            .ai-visor-pill {{
                display: inline-flex;
                align-items: center;
                justify-content: center;
                background: #18181B;
                color: #FFFFFF;
                font-size: 12.5px;
                font-weight: 700;
                padding: 5px 14px;
                border-radius: 999px;
                box-shadow: 0 4px 12px rgba(24, 24, 27, 0.2), inset 0 0 8px rgba(217, 70, 239, 0.5);
                border: 2px solid rgba(255, 255, 255, 0.9);
            }}
            .subtitle {{
                font-size: 27px;
                font-weight: 500;
                letter-spacing: -0.5px;
                color: #1F2937;
                margin-top: 4px;
                margin-bottom: 16px;
            }}
            .speech-bubble {{
                background: rgba(255, 255, 255, 0.95);
                border: 1px solid #FFFFFF;
                border-radius: 20px 20px 20px 6px;
                padding: 12px 18px;
                font-size: 13.5px;
                font-weight: 600;
                color: #374151;
                width: fit-content;
                max-width: 250px;
                margin-left: auto;
                margin-right: 6px;
                box-shadow: 0 10px 24px rgba(139, 92, 246, 0.1);
                transition: all 0.25s ease;
            }}
            .speech-dot {{
                width: 10px;
                height: 10px;
                border-radius: 50%;
                background: rgba(255, 255, 255, 0.95);
                margin: 5px 125px 6px auto;
            }}

            .bot-stage {{
                display: flex;
                flex-direction: column;
                align-items: center;
                justify-content: center;
                padding: 6px 0 12px 0;
                cursor: pointer;
                user-select: none;
                animation: botFloat 3.6s ease-in-out infinite;
            }}
            .bot-head {{
                width: 148px;
                height: 104px;
                border-radius: 38px;
                background: linear-gradient(160deg, #FFFFFF 15%, #E5E7EB 75%, #CBD5E1 100%);
                box-shadow:
                    0 18px 34px rgba(107, 114, 128, 0.18),
                    inset 0 4px 10px #FFFFFF,
                    inset 0 -6px 12px rgba(148, 163, 184, 0.35);
                display: flex;
                align-items: center;
                justify-content: center;
                position: relative;
                z-index: 2;
                animation: headTilt 5s ease-in-out infinite;
            }}
            .bot-head::before, .bot-head::after {{
                content: "";
                position: absolute;
                width: 12px;
                height: 36px;
                background: linear-gradient(180deg, #F3F4F6, #CBD5E1);
                border-radius: 10px;
            }}
            .bot-head::before {{ left: -8px; }}
            .bot-head::after {{ right: -8px; }}

            .bot-visor {{
                width: 118px;
                height: 76px;
                border-radius: 26px;
                background: radial-gradient(circle at 50% 35%, #272038 0%, #0F0C18 100%);
                display: flex;
                flex-direction: column;
                align-items: center;
                justify-content: center;
                gap: 8px;
                box-shadow: inset 0 2px 8px rgba(255, 255, 255, 0.15);
                position: relative;
            }}
            .cheeks {{
                position: absolute;
                width: 92px;
                display: flex;
                justify-content: space-between;
                top: 43px;
                opacity: 0.75;
            }}
            .cheek {{
                width: 12px;
                height: 6px;
                border-radius: 50%;
                background: #F472B6;
                filter: blur(2px);
            }}
            .bot-eyes {{
                display: flex;
                gap: 28px;
                align-items: center;
                height: 16px;
            }}
            .bot-eye {{
                width: 20px;
                height: 11px;
                border-top: 4px solid #E879F9;
                border-radius: 50% 50% 0 0;
                box-shadow: 0 -4px 14px #E879F9, 0 0 18px #D946EF;
                transition: all 0.2s ease;
                animation: eyeBlink 4.2s infinite;
            }}
            .bot-stage.winking .bot-eye.right {{
                height: 3px;
                border-top: 3px solid #F0ABFC;
                border-radius: 4px;
                transform: translateY(3px);
                animation: none;
            }}
            .bot-smile {{
                width: 18px;
                height: 9px;
                background: #F472B6;
                border-radius: 0 0 14px 14px;
                box-shadow: 0 0 12px #F472B6;
                transition: all 0.15s ease;
            }}
            .bot-stage.talking .bot-smile {{
                animation: mouthTalk 0.28s ease-in-out infinite alternate;
            }}
            .bot-torso-wrap {{
                display: flex;
                align-items: flex-start;
                justify-content: center;
                gap: 6px;
                margin-top: -6px;
            }}
            .bot-arm {{
                width: 24px;
                height: 62px;
                border-radius: 16px;
                background: linear-gradient(160deg, #FFFFFF 20%, #D1D5DB 100%);
                box-shadow: 0 10px 20px rgba(107, 114, 128, 0.15);
                margin-top: 10px;
                transform-origin: top center;
            }}
            .bot-arm.left {{ transform: rotate(18deg); }}
            .bot-arm.right {{
                transform: rotate(-18deg);
                animation: waveHello 2.6s ease-in-out infinite;
            }}
            .bot-body {{
                width: 96px;
                height: 84px;
                border-radius: 26px 26px 46px 46px;
                background: linear-gradient(165deg, #FFFFFF 15%, #E2E8F0 78%, #CBD5E1 100%);
                box-shadow:
                    0 20px 30px rgba(107, 114, 128, 0.18),
                    inset 0 -6px 12px rgba(148, 163, 184, 0.3);
            }}
            .bot-shadow {{
                width: 90px;
                height: 14px;
                border-radius: 50%;
                background: radial-gradient(circle, rgba(139, 92, 246, 0.25) 0%, transparent 72%);
                margin-top: 10px;
            }}
            .hi-btn-row {{
                display: flex;
                justify-content: center;
                margin-top: 10px;
            }}
            .hi-pill {{
                background: rgba(255, 255, 255, 0.92);
                border: 1px solid #FFFFFF;
                border-radius: 999px;
                padding: 7px 16px;
                font-size: 12.5px;
                font-weight: 700;
                color: #7C3AED;
                cursor: pointer;
                box-shadow: 0 6px 16px rgba(139, 92, 246, 0.12);
                transition: transform 0.18s ease;
            }}
            .hi-pill:hover {{
                transform: scale(1.04);
                background: #FFFFFF;
            }}

            @keyframes botFloat {{
                0%, 100% {{ transform: translateY(0px); }}
                50% {{ transform: translateY(-7px); }}
            }}
            @keyframes headTilt {{
                0%, 100% {{ transform: rotate(0deg); }}
                25% {{ transform: rotate(-3deg); }}
                75% {{ transform: rotate(3deg); }}
            }}
            @keyframes eyeBlink {{
                0%, 46%, 50%, 96%, 100% {{ transform: scaleY(1); }}
                48%, 98% {{ transform: scaleY(0.15); }}
            }}
            @keyframes waveHello {{
                0%, 100% {{ transform: rotate(-18deg); }}
                20% {{ transform: rotate(-125deg); }}
                30% {{ transform: rotate(-100deg); }}
                40% {{ transform: rotate(-130deg); }}
                50% {{ transform: rotate(-105deg); }}
                65% {{ transform: rotate(-18deg); }}
            }}
            @keyframes mouthTalk {{
                0% {{ height: 6px; width: 15px; border-radius: 0 0 12px 12px; }}
                100% {{ height: 14px; width: 20px; border-radius: 50%; }}
            }}
        </style>
        </head>
        <body>
        <div class="milo-onboard-card">
            <div class="title-row">
                <span>Meet Milo</span>
                <span class="ai-visor-pill">AI</span>
            </div>
            <div class="subtitle">Your Smart AI Assistant</div>

            <div id="speechBubble" class="speech-bubble">
                👋 Hi there! I'm Milo.<br>Ready to help you today!
            </div>
            <div class="speech-dot"></div>

            <div id="botStage" class="bot-stage" title="Tap Milo to hear greeting">
                <div class="bot-head">
                    <div class="bot-visor">
                        <div class="cheeks">
                            <div class="cheek"></div>
                            <div class="cheek"></div>
                        </div>
                        <div class="bot-eyes">
                            <div class="bot-eye left"></div>
                            <div class="bot-eye right"></div>
                        </div>
                        <div class="bot-smile"></div>
                    </div>
                </div>
                <div class="bot-torso-wrap">
                    <div class="bot-arm left"></div>
                    <div class="bot-body"></div>
                    <div class="bot-arm right"></div>
                </div>
                <div class="bot-shadow"></div>
            </div>

            <div class="hi-btn-row">
                <button type="button" id="sayHiBtn" class="hi-pill">🔊 Tap to Hear Milo Say Hi</button>
            </div>
        </div>

        <script>
            const botStage = document.getElementById("botStage");
            const speechBubble = document.getElementById("speechBubble");
            const sayHiBtn = document.getElementById("sayHiBtn");
            const voiceEnabled = {voice_enabled_js};
            const voiceLang = {lang_js};
            const voiceRate = {rate_js};

            const greetings = [
                "👋 Hi there! I'm Milo, your smart AI assistant. How can I help you today?",
                "✨ Hello! Ready to brainstorm, summarize, or chat whenever you are!",
                "😊 Hey! Tap Get Started below and ask me anything!"
            ];
            let greetIdx = 0;

            function performGreeting(speakOut) {{
                const line = greetings[greetIdx % greetings.length];
                greetIdx++;
                speechBubble.textContent = line;
                botStage.classList.add("winking", "talking");

                if (speakOut && voiceEnabled && ("speechSynthesis" in window)) {{
                    window.speechSynthesis.cancel();
                    const cleanLine = line.replace(/[👋✨😊]/g, "").trim();
                    const utter = new SpeechSynthesisUtterance(cleanLine);
                    utter.lang = voiceLang;
                    utter.rate = voiceRate;
                    utter.onend = () => {{
                        botStage.classList.remove("talking", "winking");
                    }};
                    utter.onerror = () => {{
                        botStage.classList.remove("talking", "winking");
                    }};
                    window.speechSynthesis.speak(utter);
                }} else {{
                    setTimeout(() => {{
                        botStage.classList.remove("talking", "winking");
                    }}, 1800);
                }}
            }}

            botStage.onclick = () => performGreeting(true);
            sayHiBtn.onclick = () => performGreeting(true);
        </script>
        </body>
        </html>
        """,
        height=450,
    )


def render_tts_speaker_bridge(
    text_to_speak: str | None,
    rate: float,
    lang: str,
    gender_pref: str,
):
    """Lightweight browser SpeechSynthesis controller styled in Milo Pastel."""
    if not text_to_speak:
        return

    payload_json = json.dumps(
        {
            "text": text_to_speak,
            "rate": rate,
            "lang": lang,
            "gender": gender_pref,
        }
    )

    components.html(
        f"""
        <!DOCTYPE html>
        <html>
        <head>
        <style>
            @import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@600;700&display=swap');
            * {{ box-sizing: border-box; margin: 0; padding: 0; }}
            body {{
                background: transparent;
                font-family: 'Plus Jakarta Sans', sans-serif;
                color: #18181B;
                overflow: hidden;
            }}
            .tts-bar {{
                display: flex;
                align-items: center;
                justify-content: space-between;
                gap: 10px;
                background: rgba(255, 255, 255, 0.92);
                border: 1.5px solid #FFFFFF;
                border-radius: 999px;
                padding: 8px 16px;
                box-shadow: 0 8px 20px rgba(139, 92, 246, 0.12);
            }}
            .tts-status {{
                font-size: 12px;
                font-weight: 700;
                color: #7C3AED;
                display: flex;
                align-items: center;
                gap: 8px;
            }}
            .tts-btns {{
                display: flex;
                gap: 6px;
            }}
            button {{
                background: #F5F3FF;
                border: 1px solid rgba(139, 92, 246, 0.2);
                color: #4C1D95;
                border-radius: 999px;
                padding: 5px 12px;
                font-size: 11.5px;
                font-weight: 600;
                cursor: pointer;
            }}
            button:hover {{
                background: #EDE9FE;
            }}
        </style>
        </head>
        <body>
        <div class="tts-bar">
            <div class="tts-status" id="ttsStatus">🔊 Milo is speaking...</div>
            <div class="tts-btns">
                <button type="button" id="pauseBtn">⏸ Pause</button>
                <button type="button" id="resumeBtn">▶ Resume</button>
                <button type="button" id="stopBtn">⏹ Stop</button>
            </div>
        </div>
        <script>
            const cfg = {payload_json};
            const statusEl = document.getElementById("ttsStatus");
            const synth = window.speechSynthesis;

            function pickVoice() {{
                const voices = synth.getVoices() || [];
                if (!voices.length) return null;
                const langPrefix = (cfg.lang || "en-US").split("-")[0].toLowerCase();
                let pool = voices.filter(v => v.lang.toLowerCase().startsWith(langPrefix));
                if (!pool.length) pool = voices;

                if (cfg.gender === "Female") {{
                    const f = pool.find(v => /female|zira|samantha|aria|google us english|heera/i.test(v.name));
                    if (f) return f;
                }} else if (cfg.gender === "Male") {{
                    const m = pool.find(v => /male|david|mark|alex|daniel|ravi/i.test(v.name));
                    if (m) return m;
                }}
                return pool[0];
            }}

            function startSpeaking() {{
                if (!("speechSynthesis" in window)) {{
                    statusEl.textContent = "Speech output unsupported in this browser.";
                    return;
                }}
                synth.cancel();
                const utter = new SpeechSynthesisUtterance(cfg.text);
                utter.rate = cfg.rate || 1.0;
                utter.lang = cfg.lang || "en-US";
                const chosen = pickVoice();
                if (chosen) utter.voice = chosen;

                utter.onstart = () => {{ statusEl.textContent = "🔊 Milo is speaking..."; }};
                utter.onend = () => {{ statusEl.textContent = "✓ Finished speaking"; }};
                utter.onerror = () => {{ statusEl.textContent = "⚠ Voice playback interrupted"; }};
                synth.speak(utter);
            }}

            document.getElementById("pauseBtn").onclick = () => {{
                if (synth.speaking && !synth.paused) {{
                    synth.pause();
                    statusEl.textContent = "⏸ Speech paused";
                }}
            }};
            document.getElementById("resumeBtn").onclick = () => {{
                if (synth.paused) {{
                    synth.resume();
                    statusEl.textContent = "🔊 Milo is speaking...";
                }}
            }};
            document.getElementById("stopBtn").onclick = () => {{
                synth.cancel();
                statusEl.textContent = "⏹ Speech stopped";
            }};

            if (synth.getVoices().length === 0) {{
                synth.onvoiceschanged = startSpeaking;
            }} else {{
                startSpeaking();
            }}
        </script>
        </body>
        </html>
        """,
        height=54,
    )


def render_dedicated_voice_console():
    """Screen 3: Pastel Voice Screen that auto-submits or manually submits directly to Streamlit chat."""
    lang_code = st.session_state.voice_lang
    rate_val = st.session_state.voice_rate
    gender_pref = st.session_state.voice_gender_pref
    latest_reply = ""
    hist = get_chat_history(limit=20)
    for m in reversed(hist):
        if m.get("role") == "assistant":
            latest_reply = clean_markdown_for_speech(m.get("content", ""))
            break

    config_json = json.dumps(
        {
            "lang": lang_code,
            "rate": rate_val,
            "gender": gender_pref,
            "latestReply": latest_reply,
            "autoSpeak": st.session_state.voice_auto_speak,
        }
    )

    components.html(
        f"""
        <!DOCTYPE html>
        <html>
        <head>
        <style>
            @import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap');
            * {{ box-sizing: border-box; margin: 0; padding: 0; }}
            body {{
                background: transparent;
                font-family: 'Plus Jakarta Sans', sans-serif;
                color: #18181B;
            }}
            .voice-card {{
                background: linear-gradient(165deg, rgba(235, 222, 252, 0.88) 0%, rgba(255, 255, 255, 0.88) 55%, rgba(253, 236, 224, 0.88) 100%);
                border: 1.5px solid #FFFFFF;
                border-radius: 32px;
                padding: 26px 26px 22px 26px;
                box-shadow: 0 20px 50px rgba(139, 92, 246, 0.12);
            }}
            .fading-prompt {{
                font-size: 20px;
                line-height: 1.45;
                font-weight: 500;
                letter-spacing: -0.3px;
                background: linear-gradient(180deg, rgba(24, 24, 27, 0.24) 0%, rgba(24, 24, 27, 0.72) 45%, #18181B 100%);
                -webkit-background-clip: text;
                -webkit-text-fill-color: transparent;
                margin-bottom: 14px;
            }}
            .transcript-box {{
                width: 100%;
                min-height: 62px;
                background: rgba(255, 255, 255, 0.88);
                border: 1.5px solid #FFFFFF;
                border-radius: 18px;
                padding: 12px 15px;
                color: #18181B;
                font-family: inherit;
                font-size: 14.5px;
                line-height: 1.5;
                margin-bottom: 14px;
                resize: vertical;
                outline: none;
                box-shadow: 0 6px 18px rgba(139, 92, 246, 0.06);
            }}
            .transcript-box:focus {{
                border-color: #A78BFA;
            }}
            .auto-toggle-row {{
                display: flex;
                align-items: center;
                justify-content: center;
                gap: 8px;
                font-size: 12.5px;
                font-weight: 600;
                color: #4B5563;
                margin-bottom: 10px;
            }}
            .mic-center {{
                text-align: center;
                margin: 4px 0 16px 0;
            }}
            .listening-label {{
                font-size: 13px;
                font-weight: 600;
                color: #374151;
                margin-bottom: 14px;
            }}
            .mic-orb-btn {{
                width: 74px;
                height: 74px;
                border-radius: 50%;
                background: #FFFFFF;
                border: 2px solid rgba(167, 139, 250, 0.35);
                box-shadow: 0 0 0 12px rgba(255, 255, 255, 0.45), 0 12px 30px rgba(139, 92, 246, 0.22);
                display: inline-flex;
                align-items: center;
                justify-content: center;
                font-size: 28px;
                color: #7C3AED;
                cursor: pointer;
                transition: transform 0.2s ease, box-shadow 0.2s ease;
            }}
            .mic-orb-btn:hover {{
                transform: scale(1.05);
            }}
            .listening .mic-orb-btn {{
                animation: pulseMic 1.2s ease-in-out infinite;
                border-color: #8B5CF6;
            }}
            .bottom-wave-bar {{
                display: flex;
                align-items: center;
                justify-content: space-between;
                gap: 12px;
                margin-top: 8px;
            }}
            .circle-icon-btn {{
                width: 42px;
                height: 42px;
                border-radius: 50%;
                background: rgba(255, 255, 255, 0.9);
                border: 1px solid #FFFFFF;
                color: #18181B;
                font-size: 16px;
                cursor: pointer;
                display: inline-flex;
                align-items: center;
                justify-content: center;
                box-shadow: 0 4px 14px rgba(139, 92, 246, 0.08);
            }}
            .circle-icon-btn:hover {{
                background: #FFFFFF;
                color: #7C3AED;
            }}
            .waveform {{
                display: flex;
                align-items: center;
                justify-content: center;
                gap: 3px;
                height: 32px;
                flex: 1;
            }}
            .wave-bar {{
                width: 2.5px;
                background: #374151;
                border-radius: 4px;
                transition: height 0.2s ease;
            }}
            .listening .wave-bar {{
                background: #7C3AED;
                animation: waveDance 0.7s ease-in-out infinite alternate;
            }}
            .action-pills {{
                display: flex;
                justify-content: center;
                gap: 8px;
                margin-top: 14px;
                flex-wrap: wrap;
            }}
            .pill-btn {{
                background: rgba(255, 255, 255, 0.92);
                border: 1px solid #FFFFFF;
                border-radius: 999px;
                padding: 8px 16px;
                font-size: 12.5px;
                font-weight: 700;
                color: #4C1D95;
                cursor: pointer;
                box-shadow: 0 4px 12px rgba(139, 92, 246, 0.08);
            }}
            .pill-btn.primary {{
                background: linear-gradient(135deg, #8B5CF6, #7C3AED);
                color: #FFFFFF;
                border: none;
            }}
            .pill-btn:hover {{
                transform: translateY(-1px);
            }}
            @keyframes pulseMic {{
                0%, 100% {{ box-shadow: 0 0 0 10px rgba(167, 139, 250, 0.25), 0 12px 28px rgba(139, 92, 246, 0.25); }}
                50% {{ box-shadow: 0 0 0 20px rgba(167, 139, 250, 0.12), 0 12px 34px rgba(139, 92, 246, 0.35); }}
            }}
            @keyframes waveDance {{
                0% {{ transform: scaleY(0.45); }}
                100% {{ transform: scaleY(1.35); }}
            }}
        </style>
        </head>
        <body>
        <div id="stage" class="voice-card">
            <div class="fading-prompt">
                Hey there, I'm Milo. How can I help you with today? Ask me anything: explanations, creative ideas, study help, or just a chat. I'm ready whenever you are. Feel free to start now, I'm listening, always, okay.
            </div>

            <textarea id="transcriptBox" class="transcript-box" placeholder="Tap the mic below and speak — your question will send automatically!"></textarea>

            <div class="auto-toggle-row">
                <input type="checkbox" id="autoSendChk" checked />
                <label for="autoSendChk">Auto-send to Milo immediately after speaking</label>
            </div>

            <div class="mic-center">
                <div id="statePill" class="listening-label">Tap mic to start listening...</div>
                <button type="button" id="startBtn" class="mic-orb-btn" title="Start Listening">🎙️</button>
            </div>

            <div class="bottom-wave-bar">
                <button type="button" id="clearTxtBtn" class="circle-icon-btn" title="Clear transcript">🗑️</button>
                <div class="waveform" id="waveform"></div>
                <button type="button" id="stopListenBtn" class="circle-icon-btn" title="Pause / Stop">⏸️</button>
            </div>

            <div class="action-pills">
                <button type="button" id="sendNowBtn" class="pill-btn primary">✨ Send to Milo Now</button>
                <button type="button" id="speakLastBtn" class="pill-btn">🔊 Speak Last Reply</button>
                <button type="button" id="endVoiceBtn" class="pill-btn">⏹ Stop Audio</button>
            </div>
        </div>

        <script>
            const cfg = {config_json};
            const stage = document.getElementById("stage");
            const statePill = document.getElementById("statePill");
            const transcriptBox = document.getElementById("transcriptBox");
            const autoSendChk = document.getElementById("autoSendChk");
            const startBtn = document.getElementById("startBtn");
            const stopListenBtn = document.getElementById("stopListenBtn");
            const clearTxtBtn = document.getElementById("clearTxtBtn");
            const sendNowBtn = document.getElementById("sendNowBtn");
            const speakLastBtn = document.getElementById("speakLastBtn");
            const endVoiceBtn = document.getElementById("endVoiceBtn");

            const waveContainer = document.getElementById("waveform");
            const heights = [6, 12, 8, 18, 26, 14, 22, 10, 28, 16, 12, 24, 30, 18, 12, 26, 20, 10, 22, 14, 8, 14, 6];
            heights.forEach((h, idx) => {{
                const bar = document.createElement("div");
                bar.className = "wave-bar";
                bar.style.height = h + "px";
                bar.style.animationDelay = (idx * 0.05) + "s";
                waveContainer.appendChild(bar);
            }});

            function submitToParentStreamlit(textToSend) {{
                const clean = (textToSend || "").trim();
                if (!clean) {{
                    statePill.textContent = "Speak or type a message first";
                    return false;
                }}
                try {{
                    const parentDoc = window.parent.document;
                    const chatTextarea = parentDoc.querySelector('div[data-testid="stChatInput"] textarea');
                    if (chatTextarea) {{
                        const nativeSetter = Object.getOwnPropertyDescriptor(
                            window.parent.HTMLTextAreaElement.prototype,
                            "value"
                        ).set;
                        nativeSetter.call(chatTextarea, clean);
                        chatTextarea.dispatchEvent(new Event("input", {{ bubbles: true }}));

                        setTimeout(() => {{
                            const sendBtn = parentDoc.querySelector('div[data-testid="stChatInput"] button');
                            if (sendBtn && !sendBtn.disabled) {{
                                sendBtn.click();
                            }} else {{
                                chatTextarea.dispatchEvent(
                                    new KeyboardEvent("keydown", {{
                                        key: "Enter",
                                        code: "Enter",
                                        keyCode: 13,
                                        which: 13,
                                        bubbles: true
                                    }})
                                );
                            }}
                        }}, 120);
                        statePill.textContent = "🚀 Sending to Milo...";
                        return true;
                    }}
                }} catch (err) {{
                    console.error("Direct submit fallback:", err);
                }}
                statePill.textContent = "Could not auto-submit — please use the input box below.";
                return false;
            }}

            const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
            let recognition = null;
            let isListening = false;
            let capturedFinal = false;

            if (!SpeechRecognition) {{
                statePill.textContent = "Speech recognition unavailable in this browser (use Chrome/Edge)";
                startBtn.disabled = true;
            }} else {{
                recognition = new SpeechRecognition();
                recognition.lang = cfg.lang || "en-US";
                recognition.interimResults = true;
                recognition.continuous = false;

                recognition.onstart = () => {{
                    isListening = true;
                    capturedFinal = false;
                    stage.className = "voice-card listening";
                    statePill.textContent = "Listening...";
                }};

                recognition.onresult = (event) => {{
                    let finalTranscript = "";
                    let interimTranscript = "";
                    for (let i = event.resultIndex; i < event.results.length; ++i) {{
                        if (event.results[i].isFinal) {{
                            finalTranscript += event.results[i][0].transcript;
                        }} else {{
                            interimTranscript += event.results[i][0].transcript;
                        }}
                    }}
                    if (finalTranscript) {{
                        capturedFinal = true;
                        transcriptBox.value = (transcriptBox.value + " " + finalTranscript).trim();
                    }} else if (interimTranscript) {{
                        statePill.textContent = "Hearing: " + interimTranscript;
                    }}
                }};

                recognition.onerror = (event) => {{
                    isListening = false;
                    stage.className = "voice-card";
                    statePill.textContent = event.error === "not-allowed"
                        ? "Microphone permission denied in browser settings"
                        : "Notice: " + event.error;
                }};

                recognition.onend = () => {{
                    isListening = false;
                    stage.className = "voice-card";
                    const spokenText = transcriptBox.value.trim();
                    if (spokenText && autoSendChk.checked && capturedFinal) {{
                        submitToParentStreamlit(spokenText);
                    }} else if (spokenText) {{
                        statePill.textContent = "Ready — click 'Send to Milo Now'";
                    }} else {{
                        statePill.textContent = "Tap mic to start listening...";
                    }}
                }};
            }}

            startBtn.onclick = () => {{
                if (!recognition || isListening) return;
                window.speechSynthesis && window.speechSynthesis.cancel();
                try {{
                    recognition.start();
                }} catch (e) {{}}
            }};

            stopListenBtn.onclick = () => {{
                if (recognition && isListening) recognition.stop();
                if ("speechSynthesis" in window) window.speechSynthesis.cancel();
                stage.className = "voice-card";
                statePill.textContent = "Paused";
            }};

            clearTxtBtn.onclick = () => {{
                transcriptBox.value = "";
                statePill.textContent = "Cleared";
            }};

            sendNowBtn.onclick = () => {{
                submitToParentStreamlit(transcriptBox.value);
            }};

            speakLastBtn.onclick = () => {{
                if (!cfg.latestReply || !("speechSynthesis" in window)) return;
                window.speechSynthesis.cancel();
                const utter = new SpeechSynthesisUtterance(cfg.latestReply);
                utter.lang = cfg.lang || "en-US";
                utter.rate = cfg.rate || 1.0;
                utter.onstart = () => {{
                    stage.className = "voice-card listening";
                    statePill.textContent = "Milo is speaking...";
                }};
                utter.onend = () => {{
                    stage.className = "voice-card";
                    statePill.textContent = "Tap mic to start listening...";
                }};
                window.speechSynthesis.speak(utter);
            }};

            endVoiceBtn.onclick = () => {{
                if (recognition && isListening) recognition.stop();
                if ("speechSynthesis" in window) window.speechSynthesis.cancel();
                stage.className = "voice-card";
                statePill.textContent = "Stopped";
            }};
        </script>
        </body>
        </html>
        """,
        height=515,
    )


# ============================================================
# 5. TRANSLUCENT LIGHT GLASS SIDEBAR
# ============================================================

with st.sidebar:
    st.html("""
    <div class="milo-brand-header">
        <div class="milo-brand-orb-mini"></div>
        <div class="milo-brand-name">Milo</div>
        <span class="milo-brand-badge">AI</span>
    </div>
    """)

    if st.button("＋  New Chat", key="sb_new_chat", type="primary", use_container_width=True):
        archive_current_session_if_needed()
        clear_chat()
        st.session_state.show_onboarding = False
        st.session_state.view_mode = "chat"
        st.session_state.show_doc_drawer = False
        st.session_state.speak_text_queue = None
        st.rerun()

    st.html('<div class="milo-sidebar-label">Screens & Modes</div>')

    nav1, nav2 = st.columns(2)
    with nav1:
        if st.button(
            "💬 Chat",
            key="sb_mode_general",
            type="primary" if st.session_state.chat_mode == "General Chat" and not st.session_state.show_onboarding else "secondary",
            use_container_width=True,
        ):
            st.session_state.show_onboarding = False
            st.session_state.view_mode = "chat"
            st.session_state.chat_mode = "General Chat"
            st.session_state.show_doc_drawer = False
            st.rerun()
    with nav2:
        if st.button(
            "📄 Docs",
            key="sb_mode_doc",
            type="primary" if st.session_state.chat_mode == "Document Chat" and not st.session_state.show_onboarding else "secondary",
            use_container_width=True,
        ):
            st.session_state.show_onboarding = False
            st.session_state.view_mode = "chat"
            st.session_state.chat_mode = "Document Chat"
            st.session_state.show_doc_drawer = True
            st.rerun()

    nav3, nav4 = st.columns(2)
    with nav3:
        if st.button("🎙 Voice", key="sb_voice_toggle", use_container_width=True):
            st.session_state.show_onboarding = False
            st.session_state.view_mode = "voice" if st.session_state.view_mode == "chat" else "chat"
            st.rerun()
    with nav4:
        if st.button("🤖 Intro", key="sb_intro_toggle", use_container_width=True):
            st.session_state.show_onboarding = True
            st.rerun()

    st.divider()

    # Recent Conversations & History
    st.html('<div class="milo-sidebar-label">Recent Conversations</div>')
    current_hist = get_chat_history(limit=100)
    if current_hist:
        first_q = next((m.get("content", "") for m in current_hist if m.get("role") == "user"), "Active Chat")
        short_q = html.escape((first_q[:32] + "...") if len(first_q) > 32 else first_q)
        st.html(f"""
        <div class="milo-history-pill">
            <div>● {short_q}</div>
            <div class="milo-history-meta">{st.session_state.chat_mode} · {len(current_hist)} msgs</div>
        </div>
        """)

    if st.session_state.session_threads:
        for idx, thread in enumerate(st.session_state.session_threads[:5]):
            if st.button(f"🕒 {thread['title']}", key=f"restore_thread_{idx}", use_container_width=True):
                clear_chat()
                for m in thread["messages"]:
                    add_message(m.get("role", "user"), m.get("content", ""))
                st.session_state.chat_mode = thread.get("mode", "General Chat")
                st.session_state.show_onboarding = False
                st.rerun()
    elif not current_hist:
        st.caption("No conversations yet.")

    st.divider()

    # Personalization & Theme
    with st.expander("⚙ Profile & Pastel Theme", expanded=False):
        st.session_state.user_name = st.text_input(
            "Your Display Name (optional)",
            value=st.session_state.user_name,
            placeholder="Leave blank for general greeting",
        )
        st.session_state.theme_accent = st.selectbox(
            "Pastel Gradient Theme",
            list(ACCENT_PRESETS.keys()),
            index=list(ACCENT_PRESETS.keys()).index(st.session_state.theme_accent),
        )

    # Voice & Reading Mode Settings
    with st.expander("🔊 Response Mode (Voice vs Text)", expanded=False):
        mode_choice = st.radio(
            "Reply Preference",
            ["📖 Text Read (Silent)", "🔊 Voice Sunna (Auto-Speak)"],
            index=1 if st.session_state.voice_auto_speak else 0,
        )
        st.session_state.voice_auto_speak = mode_choice.startswith("🔊")

        selected_lang_label = st.selectbox(
            "Preferred Language",
            list(LANG_OPTIONS.keys()),
            index=list(LANG_OPTIONS.values()).index(st.session_state.voice_lang),
        )
        st.session_state.voice_lang = LANG_OPTIONS[selected_lang_label]

        st.session_state.voice_gender_pref = st.selectbox(
            "Voice Profile",
            ["Auto / Default", "Female", "Male"],
            index=["Auto / Default", "Female", "Male"].index(st.session_state.voice_gender_pref),
        )
        st.session_state.voice_rate = st.slider(
            "Speech Speed",
            min_value=0.7,
            max_value=1.5,
            value=float(st.session_state.voice_rate),
            step=0.1,
        )

    st.divider()
    if st.button("🗑 Clear Conversation", key="sb_clear_chat", use_container_width=True):
        clear_chat()
        st.session_state.speak_text_queue = None
        st.rerun()


# ============================================================
# 6. PROCESS QUEUED PROMPTS BEFORE RENDERING STREAM
# ============================================================

if st.session_state.pending_prompt:
    queued = st.session_state.pending_prompt
    st.session_state.pending_prompt = None
    st.session_state.show_onboarding = False
    execute_milo_query(queued)
    st.rerun()


# ============================================================
# 7. MAIN WORKSPACE: ONBOARDING -> DASHBOARD -> VOICE / CHAT
# ============================================================

history = get_chat_history(limit=100)
doc_name = st.session_state.get("document_name")
doc_text = st.session_state.get("document_text", "")

# Active TTS Player Bar ONLY when user explicitly triggers Listen or enables Voice Sunna
if st.session_state.voice_enabled and st.session_state.speak_text_queue:
    render_tts_speaker_bridge(
        st.session_state.speak_text_queue,
        st.session_state.voice_rate,
        st.session_state.voice_lang,
        st.session_state.voice_gender_pref,
    )

# ------------------------------------------------------------
# SCREEN 1: ONBOARDING SPLASH ("Meet Milo - Your Smart AI Assistant")
# ------------------------------------------------------------
if st.session_state.show_onboarding and not history:
    render_expressive_onboarding_robot()

    ob_c1, ob_c2, ob_c3 = st.columns([1.2, 2.2, 1.2])
    with ob_c2:
        if st.button("🤖   Get Started   ›››", key="onboard_get_started", type="primary", use_container_width=True):
            st.session_state.show_onboarding = False
            st.rerun()

# ------------------------------------------------------------
# SCREEN 3: DEDICATED VOICE CONVERSATION MODE
# ------------------------------------------------------------
elif st.session_state.view_mode == "voice":
    top_v1, top_v2 = st.columns([1.3, 4])
    with top_v1:
        if st.button("← Back", key="voice_back_btn", use_container_width=True):
            st.session_state.view_mode = "chat"
            st.rerun()

    render_dedicated_voice_console()

# ------------------------------------------------------------
# SCREEN 2A: DASHBOARD WELCOME SCREEN
# ------------------------------------------------------------
elif not history:
    clean_user = (st.session_state.user_name or "").strip()
    greeting_headline = f"Hello, {html.escape(clean_user)}" if clean_user else "Hello there!"

    st.html(f"""
    <div style="margin-bottom:6px;">
        <div class="milo-brand-chip">✦ Milo AI</div>
    </div>

    <div class="milo-welcome-wrap">
        <div class="milo-pearl-orb"></div>
        <h1 class="milo-hello-title">{greeting_headline}</h1>
        <p class="milo-hello-sub">Milo is here to assist you!</p>
    </div>
    """)

    # 2x2 Frosted White Action Cards
    cards = [
        {
            "icon": "🎯",
            "title": "Synthesize Data",
            "desc": "Turn meeting notes into five key team points",
            "prompt": "Synthesize my key meeting notes into five clear, actionable team bullet points.",
            "mode": "General Chat",
        },
        {
            "icon": "💡",
            "title": "Creative Brainstorm",
            "desc": "Create three taglines for a sustainable fashion brand",
            "prompt": "Create three memorable, modern taglines for a sustainable fashion brand.",
            "mode": "General Chat",
        },
        {
            "icon": "🧩",
            "title": "Explain Concept",
            "desc": "Explain complex tech simply and quickly today",
            "prompt": "Explain a complex technology topic simply and quickly using an everyday analogy.",
            "mode": "General Chat",
        },
        {
            "icon": "📄",
            "title": "Analyze Document",
            "desc": "Upload a PDF or PPTX and extract key insights fast",
            "prompt": "Summarize the key insights, main arguments, and action items from my uploaded document.",
            "mode": "Document Chat",
        },
    ]

    grid_r1 = st.columns(2)
    for idx in [0, 1]:
        c = cards[idx]
        with grid_r1[idx]:
            st.html(f"""
            <div class="milo-grid-card">
                <div class="milo-gc-header">
                    <div class="milo-gc-icon">{c["icon"]}</div>
                    <span class="milo-gc-arrow">↗</span>
                </div>
                <div class="milo-gc-title">{c["title"]}</div>
                <div class="milo-gc-desc">{c["desc"]}</div>
            </div>
            """)
            if st.button(f"Start {c['title']}", key=f"card_btn_{idx}", use_container_width=True):
                st.session_state.chat_mode = c["mode"]
                st.session_state.pending_prompt = c["prompt"]
                st.rerun()

    grid_r2 = st.columns(2)
    for offset, idx in enumerate([2, 3]):
        c = cards[idx]
        with grid_r2[offset]:
            st.html(f"""
            <div class="milo-grid-card">
                <div class="milo-gc-header">
                    <div class="milo-gc-icon">{c["icon"]}</div>
                    <span class="milo-gc-arrow">↗</span>
                </div>
                <div class="milo-gc-title">{c["title"]}</div>
                <div class="milo-gc-desc">{c["desc"]}</div>
            </div>
            """)
            if st.button(f"Start {c['title']}", key=f"card_btn_{idx}", use_container_width=True):
                st.session_state.chat_mode = c["mode"]
                if c["mode"] == "Document Chat" and not st.session_state.get("document_text"):
                    st.session_state.show_doc_drawer = True
                else:
                    st.session_state.pending_prompt = c["prompt"]
                st.rerun()

# ------------------------------------------------------------
# SCREEN 2B: ACTIVE CONVERSATION STREAM
# ------------------------------------------------------------
else:
    doc_badge_html = (
        f'<span class="milo-ctx-doc">📄 {html.escape(doc_name)} ({len(doc_text):,} chars)</span>'
        if doc_name
        else ""
    )
    st.html(f"""
    <div class="milo-context-bar">
        <div class="milo-ctx-left">
            <span class="milo-ctx-mode">✦ {html.escape(st.session_state.chat_mode.upper())}</span>
            {doc_badge_html}
        </div>
        <div style="font-size:11.5px;font-weight:600;color:#6B7280;">
            {len(history)} msgs
        </div>
    </div>
    """)

    for i, msg in enumerate(history):
        role = msg.get("role", "assistant")
        content = msg.get("content", "")
        with st.chat_message(role):
            st.markdown(content)

            if role == "assistant":
                is_last = i == len(history) - 1
                act_cols = st.columns([1.15, 1.15, 1.45, 4.25] if is_last else [1.15, 1.15, 5.7])

                with act_cols[0]:
                    if st.session_state.voice_enabled:
                        if st.button("🔊 Listen", key=f"tts_msg_{i}", use_container_width=True):
                            st.session_state.speak_text_queue = clean_markdown_for_speech(content)
                            st.session_state.speak_msg_index = i
                            st.rerun()

                with act_cols[1]:
                    if st.button("📋 Copy", key=f"copy_msg_{i}", use_container_width=True):
                        st.session_state[f"show_copy_{i}"] = not st.session_state.get(f"show_copy_{i}", False)

                if is_last:
                    with act_cols[2]:
                        if st.button("↻ Retry", key=f"regen_msg_{i}", use_container_width=True):
                            regenerate_last_response()
                            st.rerun()

                if st.session_state.get(f"show_copy_{i}", False):
                    st.code(content, language="markdown")


# ============================================================
# 8. DOCUMENT UPLOAD DRAWER & SINGLE UNIFIED WHITE PILL BAR
# ============================================================

if st.session_state.show_doc_drawer or st.session_state.chat_mode == "Document Chat":
    with st.expander(
        f"📄 Document Workspace — {doc_name if doc_name else 'Drop PDF or PPTX here'}",
        expanded=st.session_state.show_doc_drawer and not bool(doc_name),
    ):
        uploaded_file = st.file_uploader(
            "Drag and drop a PDF or PowerPoint (.pptx) file",
            type=["pdf", "pptx"],
            key="milo_v4_doc_uploader",
        )

        if uploaded_file and st.session_state.get("document_name") != uploaded_file.name:
            with st.spinner("Extracting document text..."):
                extracted_text, error = extract_document_text(uploaded_file)

            if error:
                st.error(error)
            else:
                st.session_state.document_text = extracted_text
                st.session_state.document_name = uploaded_file.name
                st.session_state.chat_mode = "Document Chat"
                st.session_state.show_onboarding = False
                st.success(f"Loaded **{uploaded_file.name}** ({len(extracted_text):,} characters indexed).")
                st.rerun()

        if doc_name and doc_text:
            preview_snippet = doc_text[:320].replace("\n", " ").strip()
            st.caption(f"**Preview:** {preview_snippet}...")
            d_col1, d_col2, d_col3 = st.columns([1.6, 1.6, 2.8])
            with d_col1:
                if st.button("✨ Summarize Doc", key="doc_quick_sum", use_container_width=True):
                    st.session_state.chat_mode = "Document Chat"
                    st.session_state.pending_prompt = (
                        "Provide a clear, structured summary of this document including key takeaways."
                    )
                    st.rerun()
            with d_col2:
                if st.button("🗑 Remove Doc", key="doc_quick_clear", use_container_width=True):
                    st.session_state.pop("document_text", None)
                    st.session_state.pop("document_name", None)
                    st.session_state.chat_mode = "General Chat"
                    st.session_state.show_doc_drawer = False
                    st.rerun()

# Unified Single-Capsule Pill Bar matching reference:
# [ ＋ ] [ Ask Milo anything... ] [ 📖 Text / 🔊 Voice ] [ 🎙 ] [ 🔵 ]
composer_placeholder = (
    f"Ask Milo about {doc_name}..."
    if st.session_state.chat_mode == "Document Chat" and doc_name
    else "Ask Milo anything..."
)

if history:
    c_plus, c_input, c_mode, c_mic, c_wave, c_clear = st.columns(
        [0.55, 4.75, 1.45, 0.55, 0.65, 0.55], gap="small"
    )
else:
    c_plus, c_input, c_mode, c_mic, c_wave = st.columns(
        [0.55, 5.25, 1.50, 0.55, 0.65], gap="small"
    )
    c_clear = None

with c_plus:
    plus_icon = "✕" if st.session_state.show_doc_drawer else "＋"
    if st.button(plus_icon, key="pill_upload_btn", help="Upload PDF or PPTX Document", use_container_width=True):
        st.session_state.show_onboarding = False
        st.session_state.show_doc_drawer = not st.session_state.show_doc_drawer
        if st.session_state.show_doc_drawer:
            st.session_state.chat_mode = "Document Chat"
        st.rerun()

with c_input:
    user_prompt = st.chat_input(composer_placeholder)

with c_mode:
    # Inline toggle matching the "Think" slot in the reference image
    mode_label = "🔊 Voice" if st.session_state.voice_auto_speak else "📖 Text"
    mode_help = "Switch between Voice Sunna (Auto-Speak) and Text Read (Silent)"
    if st.button(mode_label, key="pill_reply_mode_btn", help=mode_help, use_container_width=True):
        st.session_state.voice_auto_speak = not st.session_state.voice_auto_speak
        if not st.session_state.voice_auto_speak:
            st.session_state.speak_text_queue = None
        st.rerun()

with c_mic:
    if st.button("🎙", key="pill_mic_btn", help="Voice Dictation", use_container_width=True):
        st.session_state.show_onboarding = False
        st.session_state.view_mode = "voice"
        st.rerun()

with c_wave:
    # Circular blue primary button matching the far-right waveform orb in the reference
    wave_icon = "💬" if st.session_state.view_mode == "voice" else "ılıl"
    if st.button(
        wave_icon,
        key="pill_wave_btn",
        type="primary",
        help="Full Voice Conversation Mode",
        use_container_width=True,
    ):
        st.session_state.show_onboarding = False
        st.session_state.view_mode = "voice" if st.session_state.view_mode == "chat" else "chat"
        st.rerun()

if c_clear is not None:
    with c_clear:
        if st.button("🧹", key="pill_clear_btn", help="Clear Chat", use_container_width=True):
            clear_chat()
            st.session_state.speak_text_queue = None
            st.rerun()

if user_prompt:
    st.session_state.show_onboarding = False
    st.session_state.view_mode = "chat"
    execute_milo_query(user_prompt)
    st.rerun()
