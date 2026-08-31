"""Visual design constants for the Friday overlay UI."""

# Window chrome — a dense graphite surface, not transparent developer chrome.
BG_COLOR = "rgb(13, 15, 21)"
BORDER_COLOR = "rgb(54, 59, 73)"
CONTROL_BG_COLOR = "rgb(29, 33, 43)"
CONTROL_HOVER_COLOR = "rgb(42, 48, 62)"
INPUT_BG_COLOR = "rgb(20, 23, 31)"

# Transcript bubble palette.
FRIDAY_TEXT_COLOR = "rgb(247, 249, 255)"
FRIDAY_BUBBLE_BG = "rgb(63, 117, 232)"
FRIDAY_BUBBLE_BORDER = "rgb(92, 143, 248)"
USER_TEXT_COLOR = "rgb(245, 245, 250)"
USER_BUBBLE_BG = "rgb(37, 41, 53)"
USER_BUBBLE_BORDER = "rgb(71, 77, 94)"
TOOL_TEXT_COLOR = "rgb(168, 181, 204)"

# Status accents.
STATUS_LISTENING = "#72D6A0"
STATUS_THINKING = "#F5BE67"
STATUS_SPEAKING = "#6EA8FE"
STATUS_IDLE = "#7E8799"
STATUS_CONTROLLING = "#B59BFF"
STATUS_WAITING = "#F5BE67"
STATUS_BLOCKED = "#FF7B82"

# Typography.
FONT_MONO = "Menlo"
FONT_UI = "Avenir Next"
FONT_SIZE_SM = 10
FONT_SIZE_MD = 13
FONT_SIZE_LG = 15

# Layout.
WAVEFORM_BARS = 56
WINDOW_W = 440
WINDOW_H = 420
HEADER_H = 38
WAVEFORM_H = 58
WINDOW_MARGIN = 14
BORDER_RADIUS = 16
CAPSULE_W = 296
CAPSULE_H = 54
CAPSULE_RADIUS = 27
SHEET_W = 400
SHEET_H = 340
SHEET_ATTENTION_H = 470
BUBBLE_RADIUS = 12
BUBBLE_MAX_WIDTH_RATIO = 0.78
# Reserved horizontal space (in px) for the scrollbar gutter so bubbles never slide
# under the scrollbar when it appears.
SCROLLBAR_RESERVE = 16

# Shared controls.
ICON_BUTTON_QSS = (
    f"QPushButton {{ background: {CONTROL_BG_COLOR};"
    " color: rgb(205,211,224); border: 1px solid rgb(58,64,79);"
    f" border-radius: 9px; font-family: {FONT_UI}; font-size: 12px;"
    " padding: 5px 10px; }"
    f"QPushButton:hover {{ background: {CONTROL_HOVER_COLOR}; color: white; }}"
    "QPushButton:pressed { background: rgb(52,59,76); }"
)
DANGER_BUTTON_QSS = (
    "QPushButton { background: rgb(83,35,43);"
    " color: rgb(255,208,211); border: 1px solid rgb(139,58,69);"
    f" border-radius: 9px; padding: 5px 9px; font-family: {FONT_UI}; font-size: 10px;"
    " font-weight: 700; letter-spacing: 1px; }"
    "QPushButton:hover { background: rgb(125,35,42); color: white; }"
)
