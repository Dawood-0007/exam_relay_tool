# language: Python 3.11, file: exam_relay.py, target: Windows 10/11
# OCR -> Gemini text model -> parse "N.abc" -> click-through overlay.
# Browser keeps focus; overlay never activates. No tab switching, no capture flicker.

import sys, os, re, threading, time, logging
from pathlib import Path
from dotenv import load_dotenv
import mss
import pytesseract
from PIL import Image
from google import genai

from PySide6.QtCore import Qt, QTimer, QRect, QObject, Signal, Slot
from PySide6.QtGui import QFont, QColor, QPainter, QGuiApplication
from PySide6.QtWidgets import QApplication, QWidget

# ---------------- config ----------------
load_dotenv(Path(__file__).with_name(".env"))

CONFIG = {
    "first_capture_interval_ms": 40000,  # 40 s before the FIRST capture only
    "capture_interval_ms":       20000,  # 20 s between every subsequent cycle
    "overlay_show_ms":            3000,  # how long the answer stays on screen
    "region": None,                      # None = full active window / full screen
    "ocr_lang": "eng",
    "model": "gemini-3.5-flash-lite",
    "debug": True,
}
# ----------------------------------------

# ---------- logging ----------
def setup_logging():
    level = logging.DEBUG if CONFIG["debug"] else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )

log = logging.getLogger("exam_relay")

# ---------- capture + OCR ----------
def grab_region(region: dict) -> Image.Image:
    t0 = time.perf_counter()
    with mss.mss() as sct:
        shot = sct.grab(region)
        im = Image.frombytes("RGB", shot.size, shot.rgb)
    log.debug("grab_region: %dx%d (full page) in %.1f ms",
              im.width, im.height, (time.perf_counter() - t0) * 1000)
    return im

def ocr(im: Image.Image, lang: str) -> str:
    t0 = time.perf_counter()
    text = pytesseract.image_to_string(im, lang=lang)
    log.debug("ocr: %d chars in %.1f ms", len(text), (time.perf_counter() - t0) * 1000)
    return text

# ---------- Gemini ----------
_api_key = os.getenv("GEMINI_API_KEY")
if not _api_key:
    raise SystemExit("GEMINI_API_KEY missing — put it in .env next to the script.")

_client = genai.Client(api_key=_api_key)

_PROMPT = """You are given the raw OCR text of a single exam page.
The question is the text that appears at the TOP of the page — treat ONLY that as the question.
The answer options follow the question as a list (labelled A/B/C/D, 1/2/3/4, or unlabelled).

First decide the question type:
- If the question has 2 options (True/False, Yes/No, etc.) → position is 1 or 2 ONLY.
- If the question is single-answer multiple choice → return exactly ONE position.
- If the question is multiple-answer (e.g. "select all that apply", checkboxes) → return ALL correct positions.

IMPORTANT — how to compute the text snippet for single answers:
- IGNORE the option label (A, B, C, D, a, b, c, d, 1, 2, 3, 4, or any bullet/letter in front).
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

Examples (note the snippet comes from the TEXT, not the label):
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

def ask_gemini(ocr_text: str) -> str | None:
    prompt = _PROMPT.format(ocr_text=ocr_text[:6000])
    log.debug("ask_gemini: sending whole-page OCR (model=%s, prompt=%d chars, ocr=%d chars)",
              CONFIG["model"], len(prompt), len(ocr_text))
    t0 = time.perf_counter()
    try:
        resp = _client.models.generate_content(model=CONFIG["model"], contents=prompt)
        text = (resp.text or "").strip()
        dt = (time.perf_counter() - t0) * 1000
        log.debug("ask_gemini: raw=%r in %.1f ms", text, dt)
    except Exception as e:
        log.error("ask_gemini: error=%r", e)
        return None

    # --- Single answer: "N.abc" ---
    m_single = re.match(r"^([1-4])\.(.{1,3})$", text)
    if m_single:
        pos, snippet = m_single.group(1), m_single.group(2)
        # belt-and-braces: strip a leading label if Gemini slipped one in
        snippet = re.sub(r"^[A-Da-d1-4][\).\:\s]+", "", snippet).strip()
        snippet = snippet[:3]
        if not snippet:
            log.warning("ask_gemini: empty snippet after label strip: %r", text)
            return None
        result = f"{pos}.{snippet}"
        log.info("ask_gemini: ANSWER (single) = %s", result)
        return result

    # --- Multiple answers: "2+3+4" ---
    if re.match(r"^[1-4](\+[1-4])+$", text):
        positions = sorted({int(p) for p in text.split("+")})
        result = "+".join(str(p) for p in positions)
        log.info("ask_gemini: ANSWER (multi) = %s", result)
        return result

    log.warning("ask_gemini: response didn't match any accepted format: %r", text)
    return None

# ---------- overlay ----------
class Overlay(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("exam_relay")
        self.setWindowFlags(
            Qt.Tool | Qt.FramelessWindowHint |
            Qt.WindowStaysOnTopHint | Qt.WindowTransparentForInput |
            Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._text = ""
        self._font = QFont("Consolas", 9)  # unbold
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(CONFIG["overlay_show_ms"])
        self._hide_timer.timeout.connect(self.clear)
        self._place()

    def _place(self):
        # top-left corner of the primary screen (where Chrome's tabs sit)
        scr = QGuiApplication.primaryScreen().availableGeometry()
        w, h = 95, 28
        self.setGeometry(QRect(scr.left() + 8, scr.top() + 8, w, h))
        log.debug("overlay placed at top-left: %dx%d at (%d,%d)",
                  w, h, scr.left() + 8, scr.top() + 8)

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
        log.debug("overlay: auto-clear after %d ms", CONFIG["overlay_show_ms"])
        self._text = ""
        self.update()

    def paintEvent(self, e):
        if not self._text:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # transparent background — only draw the text
        p.setPen(QColor(0, 0, 0))
        p.setFont(self._font)
        p.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter, self._text)

# ---------- relay ----------
class Relay(QObject):
    hit = Signal(str)
    _work_done = Signal()   # worker -> main thread (queued, safe)

    def __init__(self):
        super().__init__()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.tick)
        self._busy = False
        self._cycle = 0
        self._work_done.connect(self._on_work_done, Qt.QueuedConnection)

    def start(self):
        log.info("relay started — first capture in %d ms, then %d ms between cycles",
                 CONFIG["first_capture_interval_ms"],
                 CONFIG["capture_interval_ms"])
        self.timer.start(CONFIG["first_capture_interval_ms"])

    @Slot()
    def _on_work_done(self):
        # Runs on the main thread after the worker finishes.
        self._busy = False
        log.debug("relay: next cycle in %d ms (post-cycle delay)",
                  CONFIG["capture_interval_ms"])
        self.timer.start(CONFIG["capture_interval_ms"])

    def tick(self):
        if self._busy:
            log.warning("tick: skipped — still busy")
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
                log.warning("work: no region found — skipping")
                self.hit.emit("")
                return
            log.debug("work: region=%s (whole page)", region)

            im = grab_region(region)
            txt = ocr(im, CONFIG["ocr_lang"])
            log.debug("work: ocr_first200=%r", txt[:200])

            if not txt or len(txt.strip()) < 10:
                log.warning("work: OCR produced almost nothing — skipping")
                self.hit.emit("")
                return

            display = ask_gemini(txt)
            if display is None:
                log.warning("work: gemini returned nothing")
                self.hit.emit("")
                return

            log.info("work: display=%r", display)
            self.hit.emit(display)
        except Exception:
            log.exception("work: unhandled exception")
            self.hit.emit("")
        finally:
            log.info("=== cycle %d DONE in %.1f ms ===",
                     self._cycle, (time.perf_counter() - t0) * 1000)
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
                log.debug("full_page: active window %r (%dx%d at %d,%d)",
                          w.title, w.width, w.height, left, top)
                return {"top": top, "left": left,
                        "width": w.width, "height": w.height}
            log.warning("full_page: no active window — using full monitor")
        except Exception as e:
            log.warning("full_page: pygetwindow failed (%r) — using full monitor", e)

        with mss.mss() as sct:
            m = sct.monitors[1]
            log.debug("full_page: full monitor %dx%d at %d,%d",
                      m["width"], m["height"], m["left"], m["top"])
            return {"top": m["top"], "left": m["left"],
                    "width": m["width"], "height": m["height"]}

def main():
    setup_logging()
    log.info("=" * 60)
    log.info("exam_relay starting")
    log.info("  model=%s  first_delay=%dms  cycle_delay=%dms  overlay_show=%dms  debug=%s",
             CONFIG["model"], CONFIG["first_capture_interval_ms"],
             CONFIG["capture_interval_ms"], CONFIG["overlay_show_ms"],
             CONFIG["debug"])
    log.info("  mode: WHOLE PAGE OCR -> Gemini (single / true-false / multi-answer)")
    log.info("=" * 60)

    app = QApplication(sys.argv)
    overlay = Overlay()
    overlay.show()
    relay = Relay()
    relay.hit.connect(overlay.set_text)
    relay.start()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()