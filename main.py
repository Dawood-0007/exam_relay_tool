# language: Python 3.11, file: exam_relay.py, target: Windows 10/11

import sys, os, re, threading, time, logging
from pathlib import Path
from dotenv import load_dotenv
import mss
import pytesseract
from PIL import Image
from google import genai
from groq import Groq
from openai import OpenAI

from PySide6.QtCore import Qt, QTimer, QRect, QObject, Signal, Slot
from PySide6.QtGui import QFont, QColor, QPainter, QGuiApplication
from PySide6.QtWidgets import QApplication, QWidget

# ---------------- config ----------------
load_dotenv(Path(__file__).with_name(".env"))

CONFIG = {
    "first_capture_interval_ms": 40000,
    "capture_interval_ms":       20000,
    "overlay_show_ms":            3000,
    "region": None,
    "ocr_lang": "eng",
    "gemini_model": "gemini-3.5-flash-lite",
    "groq_model": "openai/gpt-oss-120b",
    "cf_model": "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
    "debug": True,
}
# ----------------------------------------

# ---------- logging ----------
def setup_logging():
    level = logging.DEBUG if CONFIG["debug"] else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s | %(levelname)-7s | %(message)s",
                        datefmt="%H:%M:%S", stream=sys.stdout)

log = logging.getLogger("exam_relay")

# ---------- capture + OCR ----------
def grab_region(region: dict) -> Image.Image:
    t0 = time.perf_counter()
    with mss.mss() as sct:
        shot = sct.grab(region)
        im = Image.frombytes("RGB", shot.size, shot.rgb)
    log.debug("grab_region: %dx%d in %.1f ms", im.width, im.height, (time.perf_counter() - t0) * 1000)
    return im

def ocr(im: Image.Image, lang: str) -> str:
    t0 = time.perf_counter()
    text = pytesseract.image_to_string(im, lang=lang)
    log.debug("ocr: %d chars in %.1f ms", len(text), (time.perf_counter() - t0) * 1000)
    return text

# ---------- AI clients ----------
_api_key = os.getenv("GEMINI_API_KEY")
if not _api_key:
    raise SystemExit("GEMINI_API_KEY missing — put it in .env")
_gemini = genai.Client(api_key=_api_key)

_groq_key = os.getenv("GROQ_API_KEY")
_groq = Groq(api_key=_groq_key) if _groq_key else None
if not _groq_key:
    log.warning("GROQ_API_KEY missing — Groq will be skipped")

_cf_account = os.getenv("CF_ACCOUNT_ID")
_cf_token = os.getenv("CF_API_TOKEN")
_cf = None
if _cf_account and _cf_token:
    _cf = OpenAI(
        base_url=f"https://api.cloudflare.com/client/v4/accounts/{_cf_account}/ai/v1",
        api_key=_cf_token,
    )
    log.info("Cloudflare Workers AI ready (model=%s)", CONFIG["cf_model"])
else:
    log.warning("CF_ACCOUNT_ID or CF_API_TOKEN missing — Cloudflare will be skipped")

# ---------- prompt (same for all three) ----------
_PROMPT = """You are given the raw OCR text of a single exam page.
The question is the text that appears at the TOP of the page — treat ONLY that as the question.
The answer options follow the question as a list (labelled A/B/C/D, 1/2/3/4, or unlabelled).

First decide the question type:
- If the question has 2 options (True/False, Yes/No, etc.) → position is 1 or 2 ONLY.
- If the question is single-answer multiple choice → return exactly ONE position.
- If the question is multiple-answer → return ALL correct positions.

IMPORTANT — how to compute the text snippet for single answers:
- IGNORE the option label (A, B, C, D, 1, 2, 3, 4, or any bullet/letter in front).
- Use ONLY the option's actual answer text.
- Take the first three characters of that answer text.
- Do NOT include the label letter in the snippet.

Return ONLY one line, in one of these exact formats:
- Single answer (incl. True/False):  <position>.<first three characters of the option TEXT, label stripped>
- Multiple answers:                  <p1>+<p2>+<p3>   (positions only, no text, no spaces)

Rules:
- <position> is the 1-based index of the correct option (1, 2, 3, or 4).
- For multiple answers, list positions in ascending order joined by '+'. Example: 2+3+4
- Never output the label letters (A/B/C/D) anywhere.
- No explanation. No punctuation beyond the dot / plus signs. Nothing else.

Examples:
- Options: A. United States  B. Canada  C. Mexico  D. Brazil
  If B is correct → output: 2.Can
- Options: A. True  B. False
  If A is correct → output: 1.Tru
- Options: 1) Red  2) Green  3) Blue  4) Yellow
  If 2, 3, 4 are correct → output: 2+3+4

--- OCR TEXT START ---
{ocr_text}
--- OCR TEXT END ---
"""

# ---------- parse / validate ----------
def parse_answer(text: str) -> str | None:
    text = text.strip()
    m = re.match(r"^([1-4])\.(.{1,3})$", text)
    if m:
        pos, snippet = m.group(1), m.group(2)
        snippet = re.sub(r"^[A-Da-d1-4][\).\:\s]+", "", snippet).strip()[:3]
        if not snippet:
            return None
        return f"{pos}.{snippet}"
    if re.match(r"^[1-4](\+[1-4])+$", text):
        positions = sorted({int(p) for p in text.split("+")})
        return "+".join(str(p) for p in positions)
    return None

# ---------- ask each AI ----------
def ask_gemini(ocr_text: str) -> str | None:
    try:
        resp = _gemini.models.generate_content(
            model=CONFIG["gemini_model"],
            contents=_PROMPT.format(ocr_text=ocr_text[:6000]),
        )
        raw = (resp.text or "").strip()
        log.debug("gemini raw=%r", raw)
        return parse_answer(raw)
    except Exception as e:
        log.error("gemini error: %r", e)
        return None

def ask_groq(ocr_text: str) -> str | None:
    if not _groq:
        return None
    try:
        resp = _groq.chat.completions.create(
            model=CONFIG["groq_model"],
            messages=[{"role": "user", "content": _PROMPT.format(ocr_text=ocr_text[:6000])}],
            temperature=0.0,
            max_tokens=600,
        )
        raw = (resp.choices[0].message.content or "").strip()
        log.debug("groq raw=%r", raw)
        return parse_answer(raw)
    except Exception as e:
        log.error("groq error: %r", e)
        return None

def ask_cloudflare(ocr_text: str) -> str | None:
    if not _cf:
        return None
    try:
        resp = _cf.chat.completions.create(
            model=CONFIG["cf_model"],
            messages=[{"role": "user", "content": _PROMPT.format(ocr_text=ocr_text[:6000])}],
            temperature=0.0,
            max_tokens=600,
        )
        raw = (resp.choices[0].message.content or "").strip()
        log.debug("cloudflare raw=%r", raw)
        return parse_answer(raw)
    except Exception as e:
        log.error("cloudflare error: %r", e)
        return None

# ---------- voting (same hierarchy) ----------
def vote(gemini_ans: str | None, groq_ans: str | None, cf_ans: str | None) -> str | None:
    log.info("votes: gemini=%r groq=%r cloudflare=%r", gemini_ans, groq_ans, cf_ans)

    # 1. If either matches Gemini → Gemini's answer wins
    if gemini_ans:
        if groq_ans == gemini_ans or cf_ans == gemini_ans:
            log.info("vote: gemini confirmed by another AI")
            return gemini_ans

    # 2. If Gemini is empty and the other two agree → use their answer
    if not gemini_ans and groq_ans and groq_ans == cf_ans:
        log.info("vote: gemini empty, groq+cloudflare agree")
        return groq_ans

    # 3. If Groq and Cloudflare agree (regardless of Gemini) → use their answer
    if groq_ans and cf_ans and groq_ans == cf_ans:
        log.info("vote: groq+cloudflare agree (gemini=%r)", gemini_ans)
        return groq_ans

    # 4. Fallback to Gemini
    log.info("vote: fallback to gemini=%r", gemini_ans)
    return gemini_ans

# ---------- overlay ----------
class Overlay(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("exam_relay")
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                            Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._text = ""
        self._font = QFont("Consolas", 9)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(CONFIG["overlay_show_ms"])
        self._hide_timer.timeout.connect(self.clear)
        self._place()

    def _place(self):
        scr = QGuiApplication.primaryScreen().availableGeometry()
        w, h = 95, 28
        self.setGeometry(QRect(scr.left() + 8, scr.top() + 8, w, h))

    def set_text(self, t: str):
        if t != self._text:
            log.debug("overlay: text %r -> %r", self._text, t)
        self._text = t
        self.update()
        if t:
            self._hide_timer.start()
        else:
            self._hide_timer.stop()

    def clear(self):
        self._text = ""
        self.update()

    def paintEvent(self, e):
        if not self._text:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QColor(0, 0, 0))
        p.setFont(self._font)
        p.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter, self._text)

# ---------- relay ----------
class Relay(QObject):
    hit = Signal(str)
    _work_done = Signal()

    def __init__(self):
        super().__init__()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.tick)
        self._busy = False
        self._cycle = 0
        self._work_done.connect(self._on_work_done, Qt.QueuedConnection)

    def start(self):
        log.info("relay started — first capture in %d ms", CONFIG["first_capture_interval_ms"])
        self.timer.start(CONFIG["first_capture_interval_ms"])

    @Slot()
    def _on_work_done(self):
        self._busy = False
        log.debug("relay: next cycle in %d ms", CONFIG["capture_interval_ms"])
        self.timer.start(CONFIG["capture_interval_ms"])

    def tick(self):
        if self._busy:
            return
        self._cycle += 1
        log.info("=== cycle %d START ===", self._cycle)
        self._busy = True
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        t0 = time.perf_counter()
        try:
            region = CONFIG["region"] or self._full_page_region()
            if region is None:
                self.hit.emit("")
                return

            im = grab_region(region)
            txt = ocr(im, CONFIG["ocr_lang"])
            log.debug("ocr_first200=%r", txt[:200])

            if not txt or len(txt.strip()) < 10:
                log.warning("OCR produced almost nothing — skipping")
                self.hit.emit("")
                return

            gemini_ans = ask_gemini(txt)
            groq_ans = ask_groq(txt)
            cf_ans = ask_cloudflare(txt)

            display = vote(gemini_ans, groq_ans, cf_ans)
            if display:
                log.info("display=%r", display)
                self.hit.emit(display)
            else:
                log.warning("all AIs returned nothing")
                self.hit.emit("")
        except Exception:
            log.exception("unhandled exception")
            self.hit.emit("")
        finally:
            log.info("=== cycle %d DONE in %.1f ms ===", self._cycle, (time.perf_counter() - t0) * 1000)
            self._work_done.emit()

    @staticmethod
    def _full_page_region():
        try:
            import pygetwindow as gw
            wins = [w for w in gw.getAllWindows()
                    if w.isActive and w.title and w.visible
                    and "exam_relay" not in (w.title or "").lower()]
            if wins:
                w = wins[0]
                top = max(w.top, 0)
                left = max(w.left, 0)
                return {"top": top, "left": left, "width": w.width, "height": w.height}
        except Exception:
            pass
        with mss.mss() as sct:
            m = sct.monitors[1]
            return {"top": m["top"], "left": m["left"], "width": m["width"], "height": m["height"]}

def main():
    setup_logging()
    log.info("exam_relay starting (Gemini + Groq + Cloudflare voting)")

    app = QApplication(sys.argv)
    overlay = Overlay()
    overlay.show()
    relay = Relay()
    relay.hit.connect(overlay.set_text)
    relay.start()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()