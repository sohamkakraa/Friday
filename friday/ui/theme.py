"""Visual design constants for the Friday overlay UI."""

# Window chrome.
BG_COLOR = "rgba(12, 12, 18, 0.92)"
BORDER_COLOR = "rgba(255, 255, 255, 0.08)"

# Transcript bubble palette.
FRIDAY_TEXT_COLOR = "rgba(226, 232, 240, 0.96)"  # near-white
FRIDAY_BUBBLE_BG = "rgba(59, 130, 246, 0.16)"     # soft blue tint
FRIDAY_BUBBLE_BORDER = "rgba(59, 130, 246, 0.32)"
USER_TEXT_COLOR = "rgba(245, 245, 250, 0.95)"
USER_BUBBLE_BG = "rgba(255, 255, 255, 0.08)"
USER_BUBBLE_BORDER = "rgba(255, 255, 255, 0.12)"
TOOL_TEXT_COLOR = "rgba(180, 200, 220, 0.72)"

# Status accents.
STATUS_LISTENING = "#22c55e"
STATUS_THINKING = "#f59e0b"
STATUS_SPEAKING = "#3b82f6"
STATUS_IDLE = "rgba(255,255,255,0.22)"

# Typography.
FONT_MONO = "SF Mono, Menlo, 'JetBrains Mono', Courier New, monospace"
FONT_UI = "-apple-system, 'SF Pro Text', 'Inter', system-ui, sans-serif"
FONT_SIZE_SM = 11
FONT_SIZE_MD = 13
FONT_SIZE_LG = 14

# Layout.
WAVEFORM_BARS = 56
WINDOW_W = 440
WINDOW_H = 420
HEADER_H = 38
WAVEFORM_H = 58
WINDOW_MARGIN = 20
BORDER_RADIUS = 16
BUBBLE_RADIUS = 12
BUBBLE_MAX_WIDTH_RATIO = 0.78
# Reserved horizontal space (in px) for the scrollbar gutter so bubbles never slide
# under the scrollbar when it appears.
SCROLLBAR_RESERVE = 16
