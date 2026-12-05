# YOUR TOOL

A lightweight Windows tool that reads an exam question from your screen using OCR, asks Google Gemini for the correct answer, and displays the answer in a tiny always-on-top click-through overlay — **without ever stealing focus from your browser**.

- Works with single-choice, True/False (2-option), and multiple-choice questions.
- Whole-page capture: no region setup needed.
- Runs forever on a timer: first capture after **40 s**, then every **20 s** after the previous cycle finishes.
- Overlay shows the answer for **3 s**, then disappears automatically.
- Fully transparent overlay, unbold text, top-left corner, click-through (never blocks your mouse or keyboard).

> ⚠️ **Use responsibly.** This tool is provided for educational/automation purposes only. You are responsible for complying with the rules of any exam or assessment platform you use it with.

---

## Requirements (Windows only)

- **Windows 10 or 11**
- **Python 3.11+**
- **Git** (for cloning)
- **Tesseract OCR** (installed via `winget`, see below)
- **A Gemini API key** — get one free at <https://aistudio.google.com/app/apikey>
- **Groq + cloudflare API** - to check authecity of answers

---

## Setup

### 1. Clone the repository

Open **PowerShell** or **Command Prompt** and run:

```bat
git clone <YOUR_REPO_URL> exam_relay
cd exam_relay
```

### 2. Create a virtual environment

```bat
python -m venv .venv
```

### 3. Activate the virtual environment

**PowerShell:**

```powershell
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks the script, run this once in the same terminal:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

Then try activating again.

**Command Prompt (`cmd.exe`):**

```bat
.\.venv\Scripts\activate.bat
```

You should see `(.venv)` at the start of your prompt.

### 4. Install Python dependencies

```bat
pip install -r requirements.txt
```

### 5. Configure your Gemini API key

Copy the example env file:

```bat
copy .env.example .env
```

```text
GEMINI_API_KEY=your_api_key_here
GROQ_API_KEY=your-api-here
CF_ACCOUNT_ID=your-id-here
CF_API_TOKEN=your-tken-here
```


### 6. Install Tesseract OCR

The script uses `pytesseract`, which calls the `tesseract.exe` binary. Install it via `winget`:

```bat
winget install --id UB-Mannheim.TesseractOCR -e
```

After install, verify it's on `PATH` in a new terminal:

```bat
tesseract --version
```

If that prints a version (e.g., `tesseract 5.x.x`), you're ready.

If it says `'tesseract' is not recognized`, either:

1. **Add it to PATH manually:** Open **System Properties → Environment Variables → Path → Edit → New** and add:
   ```text
   C:\Program Files\Tesseract-OCR
   ```
   Then reopen your terminal.


### 7. Run the tool

With the virtual environment still activated:

```bat
python main.py
```

You'll see startup logs in the terminal:

```text
17:00:00 | INFO    | exam_relay starting
17:00:00 | INFO    |   model=gemini-3.5-flash-lite  first_delay=40000ms  cycle_delay=20000ms  overlay_show=3000ms  debug=True
17:00:00 | INFO    |   mode: WHOLE PAGE OCR -> Gemini (single / true-false / multi-answer)
17:00:00 | INFO    | relay started — first capture in 40000 ms, then 20000 ms between cycles
```

After 40 seconds the first cycle runs. Answers appear in the top-left corner of the screen for 3 seconds and the loop continues every 20 seconds.

---

## How It Works

Each cycle:

1. Waits for the timer (**40 s** first, **20 s** after each cycle).
2. Screenshots the entire active window (or the full primary monitor if no window is focused).
3. Runs Tesseract OCR on the screenshot.
4. Sends the raw OCR text to Gemini + Groq + Cloudflare with a prompt that specifies:
   - The question is at the top of the page.
   - Options follow it (labelled `A/B/C/D`, `1/2/3/4`, or unlabelled).
   - Return `<position>.<first 3 chars>` for single/True-False, or `p1+p2+p3` for multi-select.
5. Displays the returned answer in the overlay for **3 s**.

Nothing ever steals keyboard or mouse focus, so your browser stays usable the whole time.

---

## Configuration

All tunables live at the top of `main.py` in the `CONFIG` dict:

| Key | Default | Meaning |
| :--- | :--- | :--- |
| `first_capture_interval_ms` | `40000` | Delay before the very first capture (ms). |
| `capture_interval_ms` | `20000` | Delay after each cycle before the next starts (ms). |
| `overlay_show_ms` | `3000` | How long the answer stays visible (ms). |
| `region` | `None` | Set to `{"top": 0, "left": 0, "width": W, "height": H}` to lock a fixed capture box. `None` = auto full active window. |
| `ocr_lang` | `"eng"` | Tesseract language code. |
| `model` | `"gemini-3.5-flash-lite"` | Gemini model to call. |
| `debug` | `True` | Verbose logging. Set `False` for quieter output. |