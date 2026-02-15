# FRANZ — Agentic Visual Loop

## Overview

FRANZ is a self-narrative, self-adaptive AI agent that runs in a continuous loop on Windows 11. It observes a screen (real desktop or sandboxed canvas), decides what to do, executes actions, and learns from the results — all through a single growing text document that serves as both its memory and its expertise.

The agent generates Python code to interact with the world. The pipeline executes that code, captures a screenshot showing the results, and feeds everything back. Over many turns, the agent's narrative accumulates knowledge: observations become rules, strategies become methods, and the growing story functions as a transferable skill document.

**Key properties:**
- **Stdlib only** — no pip dependencies, Python 3.13+, Windows 11
- **Single source of truth** — the VLM's raw output is its memory, forwarded verbatim every turn
- **Python-native execution** — the agent writes Python, receives Python errors, sees Python output
- **Sandbox safe** — default mode writes only to a local BMP canvas, no OS input events
- **Self-improving** — the agent discovers tool behaviors through experimentation and records what it learns

---

## Architecture

FRANZ consists of four files with a strict subprocess pipeline:

```
┌─────────────────────────────────────────────────────────────────────────┐
│                              main.py                                    │
│                                                                         │
│  Orchestrator. Loads state, calls execute.py, builds VLM request,       │
│  stores response verbatim. Never modifies the VLM's text.               │
│                                                                         │
│  ┌─────────────┐    ┌──────────────┐    ┌──────────────────────┐        │
│  │  state.json  │───▶│  prev_story  │───▶│  VLM Request [3 msg] │        │
│  │  (turn N-1)  │    │  (SST)       │    │  [0] system prompt   │        │
│  └─────────────┘    └──────────────┘    │  [1] prev_story      │        │
│                                          │  [2] feedback + image │        │
│                                          └──────────┬───────────┘        │
│                                                     │                    │
│                                          ┌──────────▼───────────┐        │
│                                          │  LM Studio API       │        │
│                                          │  localhost:1234       │        │
│                                          └──────────┬───────────┘        │
│                                                     │                    │
│                                          ┌──────────▼───────────┐        │
│                                          │  raw VLM output      │        │
│                                          │  (new story, SST)    │──▶ stdout
│                                          └──────────┬───────────┘        │
│                                                     │                    │
│                                          ┌──────────▼───────────┐        │
│                                          │  state.json          │        │
│                                          │  (turn N)            │        │
│                                          └──────────────────────┘        │
└─────────────────────────────────────────────────────────────────────────┘
```

### Subprocess Data Flow

```
┌──────────┐   stdin JSON    ┌─────────────┐   stdin JSON    ┌─────────────┐
│          │────────────────▶│             │────────────────▶│             │
│  main.py │                 │ execute.py  │                 │ capture.py  │
│          │◀────────────────│             │◀────────────────│             │
└──────────┘   stdout JSON   └─────────────┘   stdout JSON   └─────────────┘

     │                             │                              │
     │  Sends:                     │  Sends:                      │  Returns:
     │  - raw (VLM text)           │  - actions[] (canonical)     │  - screenshot_b64
     │  - tools config             │  - width, height             │  - applied[]
     │  - sandbox flags            │  - marks, sandbox flags      │
     │  - dimensions               │                              │
     │                             │  Returns:                    │
     │  Receives:                  │  - executed[]                │
     │  - executed[]               │  - malformed[]               │
     │  - malformed[]              │  - ignored[]                 │
     │  - ignored[]                │  - screenshot_b64            │
     │  - screenshot_b64           │  - feedback (Python-native)  │
     │  - feedback                 │  - wants_screenshot          │
     │  - wants_screenshot         │                              │
```

---

## Multi-Turn Execution Flow

Below is a detailed simulation of three consecutive turns showing the complete data flow:

```
═══════════════════════════════════════════════════════════════════════════════
 TURN 1 — First turn, empty story
═══════════════════════════════════════════════════════════════════════════════

  state.json ──▶ story = ""  (empty, first run)

  main.py sends "" to execute.py
    │
    ▼
  execute.py:
    ├─ _extract_python_block("") ──▶ None (no block)
    ├─ feedback = "SyntaxError: no ```python block found in output."
    ├─ Calls capture.py with actions=["timestamp()"]
    │   └─ capture.py: loads/creates black canvas, draws datetime watermark
    │       Returns: screenshot_b64, applied=[]
    └─ Returns JSON to main.py

  main.py builds VLM request:
    ├─ messages[0]: system prompt (tools, rules, task)
    ├─ messages[1]: "" (empty SST — first turn)
    └─ messages[2]: "SyntaxError: no ```python block found..." + screenshot

  VLM responds:
    ┌──────────────────────────────────────────────────────────────┐
    │  I see a black screen with a timestamp at the bottom.        │
    │  I need to draw a cat. I'll start with the head outline.     │
    │  RULE: I must use a ```python block for my tool calls.       │
    │                                                              │
    │  ```python                                                   │
    │  # Start drawing the cat's head - top arc                    │
    │  drag(400, 300, 450, 270)                                    │
    │  drag(450, 270, 500, 260)                                    │
    │  drag(500, 260, 550, 270)                                    │
    │  drag(550, 270, 600, 300)                                    │
    │  ```                                                         │
    └──────────────────────────────────────────────────────────────┘

  main.py stores this VERBATIM as state.story

═══════════════════════════════════════════════════════════════════════════════
 TURN 2 — Story contains first output with 4 drags
═══════════════════════════════════════════════════════════════════════════════

  state.json ──▶ story = (the VLM output above, verbatim)

  main.py sends story to execute.py
    │
    ▼
  execute.py:
    ├─ _extract_python_block(story) ──▶ "drag(400,300,450,270)\n..."
    ├─ exec() in restricted namespace:
    │   ├─ drag(400, 300, 450, 270) ──▶ recorded: "drag(400, 300, 450, 270)"
    │   ├─ drag(450, 270, 500, 260) ──▶ recorded: "drag(450, 270, 500, 260)"
    │   ├─ drag(500, 260, 550, 270) ──▶ recorded: "drag(500, 260, 550, 270)"
    │   └─ drag(550, 270, 600, 300) ──▶ recorded: "drag(550, 270, 600, 300)"
    ├─ No exceptions ──▶ feedback = ">>> OK: 4 actions executed."
    ├─ Calls capture.py with actions=[4 drags + "timestamp()"]
    │   └─ capture.py:
    │       ├─ Loads sandbox_canvas.bmp (black)
    │       ├─ Draws 4 white lines on canvas (persistent)
    │       ├─ Saves canvas to sandbox_canvas.bmp
    │       ├─ Copies canvas buffer
    │       ├─ Draws red arrow marks with numbers 1-4 (ephemeral)
    │       ├─ Draws datetime watermark at bottom (ephemeral)
    │       ├─ Resizes to 512x288
    │       └─ Returns: screenshot_b64, applied=[4 drags]
    └─ Returns JSON to main.py

  main.py builds VLM request:
    ├─ messages[0]: system prompt
    ├─ messages[1]: previous VLM output (verbatim SST)
    └─ messages[2]: ">>> OK: 4 actions executed." + screenshot

  The screenshot shows:
    ┌──────────────────────────────────────────────────────────────┐
    │                                                              │
    │                    (black canvas)                            │
    │                                                              │
    │            ╭─white arc─────────────╮                         │
    │    [1]──▶──[2]──▶──[3]──▶──[4]                              │
    │    (red numbered arrows showing drag start/end points)       │
    │                                                              │
    │                                                              │
    │          ┌─────────────────────────────────┐                 │
    │          │ CAPTURED 2025-06-14 18:32:07    │                 │
    │          └─────────────────────────────────┘                 │
    └──────────────────────────────────────────────────────────────┘

  VLM responds:
    ┌──────────────────────────────────────────────────────────────┐
    │  I can see 4 white line segments forming the top of the      │
    │  head arc. The red arrows [1]-[4] confirm they executed.     │
    │  RULE: drag() draws white lines. Multiple drags make curves. │
    │  Now I'll complete the bottom arc to close the head circle.  │
    │                                                              │
    │  ```python                                                   │
    │  # Bottom arc of the head                                    │
    │  drag(600, 300, 580, 340)                                    │
    │  drag(580, 340, 540, 370)                                    │
    │  drag(540, 370, 500, 380)                                    │
    │  drag(500, 380, 460, 370)                                    │
    │  drag(460, 370, 420, 340)                                    │
    │  drag(420, 340, 400, 300)                                    │
    │  ```                                                         │
    └──────────────────────────────────────────────────────────────┘

═══════════════════════════════════════════════════════════════════════════════
 TURN 3 — Error scenario
═══════════════════════════════════════════════════════════════════════════════

  (Suppose the VLM makes an error in its code)

  execute.py:
    ├─ exec() runs:
    │   ├─ drag(600, 300, 580, 340) ──▶ OK, recorded
    │   ├─ drag(580, 340, 540, 370) ──▶ OK, recorded
    │   └─ drag(540, 370, "center")  ──▶ TypeError raised!
    ├─ Traceback captured:
    │   "Traceback (most recent call last):
    │      File "<actions>", line 3, in <module>
    │        drag(540, 370, "center")
    │    TypeError: drag() argument 'x2' must be a number, got str"
    ├─ feedback = traceback + "\n2 actions executed before error."
    ├─ capture.py receives 2 successful drags + timestamp
    │   └─ Canvas now shows: top arc + 2 more segments
    └─ Returns to main.py

  VLM sees the real Python error and the screenshot showing
  2 new white lines. It can correlate: lines 1-2 worked (visible),
  line 3 failed (error says why). Next turn it fixes the code.
```

---

## File Descriptions

### `main.py` — Orchestrator

The main loop that runs forever. Each turn:
1. Loads the previous VLM output (the "story") from `state.json`
2. Sends it to `execute.py` for action extraction and execution
3. Builds a 3-message VLM request: system prompt, story (SST), feedback + screenshot
4. Calls the local LM Studio API
5. Stores the raw response verbatim as the new story
6. Repeats

**Key design constraint — Single Source of Truth (SST):** The VLM's output text is NEVER modified by the pipeline. It is forwarded byte-for-byte as user message #1 in the next request. This means the model's own output is its only memory, and it has complete control over what it remembers.

### `execute.py` — Action Executor

Receives the VLM's raw text, extracts the `\`\`\`python` fenced code block, and `exec()`s it in a restricted namespace.

**The namespace contains:**
- `left_click(x, y)` — records a click action
- `right_click(x, y)` — records a right-click action
- `double_left_click(x, y)` — records a double-click action
- `drag(x1, y1, x2, y2)` — records a drag/line action
- `type("text")` — records a text typing action
- `click(x, y)` — alias for `left_click`
- `screenshot()` — requests a screenshot annotation
- `__builtins__: {}` — no imports, no file access, no eval

Each function validates arguments (real Python type checking), records the call in canonical string form, and optionally performs physical Win32 input via SendInput.

**Python-native feedback:**
- Success: `>>> OK: 5 actions executed.`
- Error: the real Python traceback + count of actions executed before the error
- No code block: `SyntaxError: no \`\`\`python block found in output.`

This means the VLM generates Python and receives Python output — matching its training data perfectly.

### `capture.py` — Screenshot Producer

Produces the screenshot image that the VLM sees each turn. Two modes:

**Sandbox mode (default):** Maintains a persistent black BMP canvas (`sandbox_canvas.bmp`). Each action draws white shapes: circles for clicks, lines for drags, bitmap text for type(). Drawings accumulate across turns and are never erased.

**Real mode:** Captures the actual Windows desktop via GDI BitBlt.

In both modes, ephemeral visual marks are drawn on a copy of the image:
- Red numbered circles for clicks
- Red numbered arrows for drags
- Red numbered diamonds for right-clicks
- Red numbered underlines for type()
- Datetime watermark at the bottom (every turn)

All mark sizes are controlled by a single `MARK_SCALE` constant for easy tuning. Marks are rendered in two passes: trail lines first (behind), then numbered shapes (on top, always readable).

### `config.py` — Hot-Reloadable Sampling Parameters

```
TEMPERATURE: float = 0.7
TOP_P: float = 0.9
MAX_TOKENS: int = 2048
```

Reloaded every turn via `importlib.reload()`. Edit while the loop is running to adjust generation behavior without restarting.

---

## Key Design Decisions

### Why `exec()` Instead of Manual Parsing

The original system used AST-based line-by-line parsing to extract action calls from the VLM's free-form text. This caused:

- **False positives**: any line with `(` ending in `)` was treated as a potential call — catching natural language, parenthetical remarks, markdown formatting
- **Wasted turns**: the VLM spent multiple iterations learning the exact syntax required by the custom parser instead of drawing
- **Synthetic errors**: manually constructed error messages that didn't match real Python behavior

The `exec()` approach solves all three:

| Aspect | Manual Parsing | exec() Approach |
|--------|---------------|-----------------|
| Extraction | Any line with `(...)` — many false positives | Only content inside ` \`\`\`python ... \`\`\` ` — zero false positives |
| Parsing | Custom AST walk, ~200 lines | Python's own parser, ~0 lines |
| Errors | Synthetic messages, sometimes misleading | Real Python tracebacks from training data |
| Partial execution | Each line independent | Sequential — actions before error are preserved |
| Extensibility | Add function: parser + validator + dispatcher + canonical form | Add function: one closure in namespace |
| Full Python access | Impossible | Remove `__builtins__: {}` (one line) |

### Why the VLM's Output is Never Modified

The SST (Single Source of Truth) guarantee is the foundation of the self-narrative architecture. The VLM's output text is:

1. Its **memory** — it reads its own previous output to know what happened
2. Its **knowledge base** — rules, methods, and observations it has recorded
3. Its **plan** — what it intends to do next
4. Its **code** — the `\`\`\`python` block with action calls

If the pipeline modified any of this (trimming, cleaning, summarizing), it would corrupt the agent's memory and break the self-improvement loop. The pipeline is intentionally transparent: it reads the text to extract actions, but never rewrites it.

### Why Python-Native Feedback

The VLM was trained on millions of Python interactions. When it sees:

```
Traceback (most recent call last):
  File "<actions>", line 3, in <module>
    drag(540, 370, "center")
TypeError: drag() argument 'x2' must be a number, got str
```

It knows exactly what went wrong and how to fix it — this is deeply embedded in its training distribution. Synthetic error messages like `"drag(540, 370, center, 0) -> ERROR: drag requires four integer arguments"` are outside the training distribution and harder for the model to reason about.

### Why Always-On Timestamps

The datetime watermark renders on every screenshot, not just when `screenshot()` is called. This gives the VLM temporal grounding every turn — it can observe that time passes between its actions, understand sequential ordering, and develop a sense of session progression. This is especially important for a 2B parameter model that benefits from consistent, predictable visual structure.

---

## Configuration

### `main.py` Constants

| Constant | Default | Description |
|----------|---------|-------------|
| `API` | `http://localhost:1234/v1/chat/completions` | LM Studio endpoint |
| `MODEL` | `qwen3-vl-2b-instruct-1m` | Model identifier |
| `WIDTH` | `512` | Output screenshot width |
| `HEIGHT` | `288` | Output screenshot height |
| `VISUAL_MARKS` | `True` | Draw red numbered overlays |
| `SANDBOX` | `True` | Use canvas instead of real desktop |
| `PHYSICAL_EXECUTION` | `False` | Send real Win32 input events |
| `DEBUG_DUMP` | `False` | Save per-turn PNG + JSON artifacts |
| `LOOP_DELAY` | `0.1` | Seconds between turns |

### `capture.py` Constants

| Constant | Default | Description |
|----------|---------|-------------|
| `MARK_SCALE` | `1.8` | Multiplier for all mark sizes (circles, fonts, lines, arrows) |

Increase `MARK_SCALE` for bigger, more readable marks at low output resolutions. Decrease for less visual clutter at high resolutions.

### `config.py` (Hot-Reloadable)

| Parameter | Default | Description |
|-----------|---------|-------------|
| `TEMPERATURE` | `0.7` | Sampling temperature |
| `TOP_P` | `0.9` | Nucleus sampling threshold |
| `MAX_TOKENS` | `2048` | Maximum response length |

Edit `config.py` while the loop is running — changes take effect next turn.

---

## Prerequisites

- Windows 11
- Python 3.13+
- LM Studio running locally with a vision-language model loaded
- No pip packages required (stdlib only)

## Running

```
python main.py
```

The agent starts immediately. On first run, it creates a blank sandbox canvas and begins the loop. VLM output is streamed to stdout for monitoring.

To reset the canvas and start fresh, delete `state.json` and `sandbox_canvas.bmp` before running.

---

## File Structure

```
franz/
├── main.py              Orchestrator loop
├── execute.py           Action executor (exec-based)
├── capture.py           Screenshot producer + visual marks
├── config.py            Hot-reloadable sampling parameters
├── state.json           Pipeline state (auto-generated)
├── sandbox_canvas.bmp   Persistent drawing canvas (auto-generated)
├── sandbox_state.json   Cursor position state (auto-generated)
└── dump/                Optional debug artifacts (when DEBUG_DUMP=True)
    └── run_YYYYMMDD_HHMMSS/
        ├── turn_0001.png
        ├── turn_0001.json
        ├── turn_0002.png
        └── ...
```

---

## How the Agent Learns

The agent's learning is entirely self-directed through its narrative text:

1. **Observation**: It sees the screenshot and feedback, notes what happened
2. **Rule formation**: It writes rules like "RULE: drag() draws a white line between two points"
3. **Method development**: It develops procedures like "METHOD FOR CIRCLES: use 8 drags going clockwise"
4. **Error correction**: When it sees a Python traceback, it reads the error and adjusts its code
5. **Knowledge accumulation**: Each turn's narrative builds on previous turns, creating a growing expertise document

Because the narrative is forwarded verbatim (SST), the agent retains everything it has written. If its output were used as a system prompt for a fresh process, that process would inherit all accumulated knowledge.

---

## License

This project is provided as-is for research and experimentation purposes.