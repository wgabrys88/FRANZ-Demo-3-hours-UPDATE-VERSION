"""
FILENAME: main.py

SYSTEM: FRANZ — Agentic Visual Loop for Windows 11 (Python 3.13, stdlib only)

BIGGER PICTURE:
    FRANZ is a self-narrative, self-adaptive AI agent loop. Each turn:
        1. The prior VLM output (the "story") is loaded from state.
        2. The story is sent to execute.py, which extracts the ```python
           fenced code block, exec()'s it in a restricted namespace to
           record and optionally physically perform actions, then delegates
           to capture.py for a screenshot and returns structured JSON
           including a Python-native feedback string.
        3. This file builds a VLM request with THREE messages:
             [0] system  — bootstrap prompt (capabilities, rules, task)
             [1] user #1 — the EXACT prior VLM output text (SST, see below)
             [2] user #2 — Python execution feedback + current screenshot
        4. The VLM responds with free-form narrative text and a single
           ```python fenced code block containing action calls.
        5. That raw response is stored VERBATIM as the new story for next turn.
        6. Repeat forever.

    The VLM's output has a simple structure: free-form narrative text plus
    a single ```python fenced code block containing action calls. Everything
    outside the block is narrative memory — the machine's growing knowledge
    base. Everything inside the block is exec()'d by execute.py.

    The narrative naturally accumulates transferable knowledge: observations
    become rules, strategies become methods, and the growing story functions
    as both memory and expertise document. If the story were given to a
    fresh process as a system prompt, that process would inherit the
    accumulated skill and understanding.

    Feedback to the VLM is Python-native: on success, a short ">>> OK: N
    actions executed." message; on error, the real Python traceback as it
    would appear in a terminal. The VLM generates Python and receives Python
    output — no invented vocabulary or artificial error formats.

    Other pipeline files:
        execute.py  — extracts ```python block from VLM text, exec()'s it
                       with a restricted action namespace, produces Python-
                       native feedback, delegates to capture.py for screenshot.
        capture.py  — produces a screenshot (real desktop or sandbox canvas),
                       draws visual marks, returns base64 PNG.
        config.py   — hot-reloadable sampling parameters (temperature, etc.).
        panel.py    — optional Wireshark-like proxy/UI; not required for pipeline.

SINGLE SOURCE OF TRUTH (SST) — ABSOLUTE RULE:
    The text received from the VLM MUST be forwarded to the next VLM call
    without ANY modification — no trimming, no cleaning, no truncation, no
    encoding change, no concatenation with other data. If the VLM produces
    malformed, empty, or nonsensical output, it is forwarded AS-IS. The
    pipeline is intentionally transparent: Python only reads the text to
    extract the ```python block (in execute.py); it never rewrites it. This
    is the foundation of the agent's self-narrative: the model's own output
    is its memory, and the pipeline must never interfere with it.

    SST is enforced structurally: the story is always user message #1,
    executor feedback is always user message #2. They are never merged.

SANDBOX SAFETY:
    When SANDBOX=True (the default), no physical input is ever sent to the
    OS. All actions are rendered onto a persistent BMP canvas file. The only
    files written are sandbox_canvas.bmp, sandbox_state.json, state.json,
    and optional debug dumps in the dump/ folder. The only network traffic
    is to the local LM Studio API at localhost:1234.

FILE PIPELINE:
    INPUTS:
        - state.story  — prior raw VLM output text (verbatim, from state.json)
        - execute.py   — returns: executed[], malformed[], ignored[],
                                  screenshot_b64, feedback
        - config.py    — TEMPERATURE, TOP_P, MAX_TOKENS (hot-reloaded each turn)
    OUTPUTS:
        - stdout       — the next raw VLM output text (verbatim, for monitoring)
        - state.json   — persisted pipeline state for crash recovery
        - dump/        — optional per-turn artifacts (JSON + PNG)

RUNTIME:
    - Windows 11, Python 3.13+
    - Stdlib only (no pip dependencies)

"""

import base64
import importlib
import json
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final

import config as franz_config

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

API: Final[str] = "http://localhost:1234/v1/chat/completions"
MODEL: Final[str] = "qwen3-vl-2b-instruct-1m"

WIDTH: Final[int] = 512
HEIGHT: Final[int] = 288
VISUAL_MARKS: Final[bool] = True
LOOP_DELAY: Final[float] = 0.1
EXECUTE_ACTIONS: Final[bool] = True

SANDBOX: Final[bool] = True
PHYSICAL_EXECUTION: Final[bool] = False
DEBUG_DUMP: Final[bool] = False

EXECUTE_SCRIPT: Final[Path] = Path(__file__).parent / "execute.py"
SANDBOX_CANVAS: Final[Path] = Path(__file__).parent / "sandbox_canvas.bmp"
STATE_FILE: Final[Path] = Path(__file__).parent / "state.json"

SYSTEM_PROMPT: Final[str] = """\
You run in a loop. Each step:
1. You read what you wrote last time. That is your only memory.
2. You see a screenshot of the screen.
3. You see Python execution output showing what worked or failed.

Then you write your next output. What you write now becomes your memory next step.

TOOLS — put all calls inside a single ```python block:
  left_click(x, y)         — click at position, draws a dot
  right_click(x, y)        — right-click, draws a small square
  double_left_click(x, y)  — double-click, draws a dot
  drag(x1, y1, x2, y2)    — draw a line from start to end
  type("text")             — type text where you last clicked
  screenshot()             — request a fresh screenshot

Coordinates: 0 to 1000. Top-left is (0,0). Bottom-right is (1000,1000).

READING THE SCREENSHOT:
The screenshot has a timestamp at the bottom showing the current time.
Red numbered marks show your actions from last turn:
- Red circle with number = left_click
- Red diamond with number = right_click
- Red arrow with number = drag (arrow points from start to end)
- Red underline with number = type
White shapes on the black canvas are your permanent drawings from all turns.
Use the red marks to verify your actions landed where you intended.

RULES:
1. All tool calls MUST be inside one ```python block. Calls outside it are ignored.
2. type() only works after left_click(). Click first to set position.
3. drag() draws white lines. Use many short drags for curves.
4. If you see a Python error in feedback, read it and fix your code.
5. If feedback says SyntaxError about no block found, add a ```python block.
6. Write notes outside the code block to remember what you learned.

IMPORTANT RULES YOU MUST FOLLOW:

Rule 1: type() only works after left_click(). You must click first to set where text goes. If you type() without clicking first, it will fail.

Rule 2: drag() draws lines. Use many short drags to make curves and shapes.

Rule 3: If feedback says "malformed", read the error message. It tells you what was wrong. Fix it next time.

Rule 4: If feedback says "no actions found", it means you did not write any tool calls. Write at least one tool call in your output.

HOW TO WRITE YOUR OUTPUT:

Write what you learned. Be specific. Use short clear sentences. Examples of good things to write:
- "I learned that drag draws a white line between two points."
- "To draw a circle I need many short drags in a ring shape."
- "My plan: first draw the head, then the ears, then the eyes."
- "The last drag went from (300,200) to (350,250). I can see it on screen."

Write what you plan to do next.
When you discover something new about how a tool works, write it down as a rule. These rules help you remember.
When you find a good method for drawing something, write it down as a step-by-step plan.
Do not repeat the same action if it did not help last time. If something is not working, try a different approach and write down why you changed.

YOUR TASK: Draw a picture of a cat on the black screen. The cat should look like a real cat — with a round head, two pointed ears, eyes, nose, mouth, whiskers, and a body. Use drag() for lines and shapes. Use left_click() for dots. Take your time, work step by step, and build the drawing piece by piece across many turns.\
""".strip()


# ---------------------------------------------------------------------------
# Tool config
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class ToolConfig:
    left_click: bool = True
    right_click: bool = True
    double_left_click: bool = True
    drag: bool = True
    type: bool = True
    screenshot: bool = True
    click: bool = True

    def to_dict(self) -> dict[str, bool]:
        return {
            "left_click": self.left_click,
            "right_click": self.right_click,
            "double_left_click": self.double_left_click,
            "drag": self.drag,
            "type": self.type,
            "screenshot": self.screenshot,
            "click": self.click,
        }


TOOLS: Final[ToolConfig] = ToolConfig()


# ---------------------------------------------------------------------------
# Pipeline state (persisted to state.json between turns)
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class PipelineState:
    story: str = ""
    turn: int = 0


def _load_state() -> PipelineState:
    """Load pipeline state from disk.  Returns defaults on any failure."""
    try:
        o = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(o, dict):
            st = PipelineState()
            st.story = str(o.get("story", ""))
            st.turn = int(o.get("turn", 0))
            return st
    except Exception:
        pass
    return PipelineState()


def _save_state(
    st: PipelineState,
    prev_story: str,
    raw: str,
    executor_result: dict[str, object],
) -> None:
    """Persist current pipeline state.  Best-effort — never crashes the loop."""
    try:
        out = {
            "turn": st.turn,
            "story": st.story,
            "prev_story": prev_story,
            "vlm_raw": raw,
            "executed": executor_result.get("executed", []),
            "malformed": executor_result.get("malformed", []),
            "ignored": executor_result.get("ignored", []),
            "wants_screenshot": executor_result.get("wants_screenshot", False),
            "execute_actions": EXECUTE_ACTIONS,
            "tools": TOOLS.to_dict(),
            "timestamp": datetime.now().isoformat(),
        }
        STATE_FILE.write_text(json.dumps(out, indent=2), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Sampling parameters (hot-reloaded from config.py each turn)
# ---------------------------------------------------------------------------

def _sampling_dict() -> dict[str, float | int]:
    return {
        "temperature": float(franz_config.TEMPERATURE),
        "top_p": float(franz_config.TOP_P),
        "max_tokens": int(franz_config.MAX_TOKENS),
    }


# ---------------------------------------------------------------------------
# VLM inference
# ---------------------------------------------------------------------------

def _infer(screenshot_b64: str, prev_story: str, feedback: str) -> str:
    """Send a request to the VLM and return its raw text response.

    Message layout (SST guarantee):
        messages[0] — system prompt (bootstrap)
        messages[1] — user #1: prev_story, forwarded VERBATIM (SST)
        messages[2] — user #2: executor feedback text + screenshot image
    """
    payload: dict[str, object] = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            # --- SST message: prior VLM output, byte-for-byte unchanged ---
            {"role": "user", "content": [{"type": "text", "text": prev_story}]},
            # --- Executor feedback + fresh screenshot (separate message) ---
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": feedback},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/png;base64,{screenshot_b64}",
                        },
                    },
                ],
            },
        ],
        **_sampling_dict(),
    }

    body_bytes = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        API, body_bytes, {"Content-Type": "application/json"}
    )

    delay = 0.5
    last_err: Exception | None = None
    for _ in range(5):
        try:
            with urllib.request.urlopen(req, timeout=None) as resp:
                body: dict[str, object] = json.load(resp)
            return body["choices"][0]["message"]["content"]  # type: ignore[index,return-value]
        except (
            urllib.error.URLError,
            urllib.error.HTTPError,
            TimeoutError,
            OSError,
        ) as e:
            last_err = e
            time.sleep(delay)
            delay = min(delay * 2.0, 8.0)

    raise RuntimeError(f"VLM request failed after retries: {last_err}")


# ---------------------------------------------------------------------------
# Executor subprocess
# ---------------------------------------------------------------------------

def _run_executor(raw: str, sandbox_reset: bool) -> dict[str, object]:
    """Call execute.py as a subprocess and return its JSON result.

    On failure (crash, bad JSON), logs to stderr and returns a safe empty
    dict so the pipeline can continue.
    """
    executor_input = json.dumps(
        {
            "raw": raw,
            "tools": TOOLS.to_dict(),
            "execute": EXECUTE_ACTIONS,
            "physical_execution": PHYSICAL_EXECUTION,
            "sandbox": SANDBOX,
            "sandbox_reset": sandbox_reset,
            "width": WIDTH,
            "height": HEIGHT,
            "marks": VISUAL_MARKS,
        }
    )
    result = subprocess.run(
        [sys.executable, str(EXECUTE_SCRIPT)],
        input=executor_input,
        capture_output=True,
        text=True,
    )

    if result.returncode != 0:
        sys.stderr.write(
            f"[main] execute.py failed (rc={result.returncode})\n"
        )
        if result.stderr:
            sys.stderr.write(
                f"[main] execute.py stderr:\n{result.stderr[:1000]}\n"
            )
        sys.stderr.flush()

    try:
        return json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        sys.stderr.write(
            f"[main] execute.py produced invalid JSON: {result.stdout[:200]!r}\n"
        )
        sys.stderr.flush()
        return {}


# ---------------------------------------------------------------------------
# Debug dump
# ---------------------------------------------------------------------------

def _dump(
    dump_dir: Path,
    turn: int,
    prev_story: str,
    raw: str,
    executor_result: dict[str, object],
) -> None:
    screenshot_b64 = str(executor_result.get("screenshot_b64", ""))
    if screenshot_b64:
        try:
            (dump_dir / f"turn_{turn:04d}.png").write_bytes(
                base64.b64decode(screenshot_b64)
            )
        except Exception:
            pass

    run_state = {
        "turn": turn,
        "story": prev_story,
        "vlm_raw": raw,
        "executed": executor_result.get("executed", []),
        "malformed": executor_result.get("malformed", []),
        "ignored": executor_result.get("ignored", []),
        "wants_screenshot": executor_result.get("wants_screenshot", False),
        "execute_actions": EXECUTE_ACTIONS,
        "tools": TOOLS.to_dict(),
        "timestamp": datetime.now().isoformat(),
    }
    (dump_dir / f"turn_{turn:04d}.json").write_text(
        json.dumps(run_state, indent=2), encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def main() -> None:
    dump_dir: Path | None = None
    if DEBUG_DUMP:
        dump_dir = Path("dump") / datetime.now().strftime("run_%Y%m%d_%H%M%S")
        dump_dir.mkdir(parents=True, exist_ok=True)

    # Ensure sandbox canvas exists before first real turn
    if SANDBOX and not SANDBOX_CANVAS.is_file():
        _run_executor("", sandbox_reset=True)

    time.sleep(1.0)

    state = _load_state()

    # sandbox_reset=True only on the very first turn of a fresh run
    # (turn==0 means no prior state was loaded). After that, False —
    # so the canvas accumulates drawings across turns.
    first_turn = state.turn == 0

    while True:
        state.turn += 1

        # Hot-reload sampling config (tolerant of syntax errors in config.py)
        try:
            importlib.reload(franz_config)
        except Exception as reload_err:
            sys.stderr.write(
                f"[main] config.py reload failed, keeping previous values: "
                f"{reload_err}\n"
            )
            sys.stderr.flush()

        # ---- prev_story is the SST: NEVER modify it ----
        prev_story = state.story

        # Reset sandbox only on the first turn of a fresh run
        sandbox_reset = first_turn
        first_turn = False

        # Run executor: parses actions from prev_story, returns feedback + screenshot
        executor_result = _run_executor(prev_story, sandbox_reset)
        screenshot_b64 = str(executor_result.get("screenshot_b64", ""))

        # Use the Python-native feedback string directly from execute.py
        feedback = str(executor_result.get("feedback", ""))

        # Call VLM — prev_story forwarded VERBATIM as user message #1
        raw = _infer(screenshot_b64, prev_story, feedback)

        # Emit raw VLM output to stdout (for monitoring / panel consumption)
        sys.stdout.write(raw)
        sys.stdout.flush()

        # Optional debug artifacts
        if dump_dir is not None:
            _dump(dump_dir, state.turn, prev_story, raw, executor_result)

        # Store the raw VLM output AS-IS for next turn (SST)
        state.story = raw
        _save_state(state, prev_story, raw, executor_result)

        time.sleep(LOOP_DELAY)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
