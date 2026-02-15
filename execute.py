"""
FILENAME: execute.py

SYSTEM: FRANZ — Agentic Visual Loop for Windows 11 (Python 3.13, stdlib only)

BIGGER PICTURE:
    This file is the ACTION EXECUTOR in the FRANZ pipeline. Each turn:
        1. main.py sends the prior VLM output text ("raw") via stdin JSON.
        2. This file extracts the content of the first ```python fenced
           code block from that text using a regex match.
        3. The extracted code is exec()'d inside a restricted namespace
           where only the known action functions (left_click, drag, type,
           etc.) are available. __builtins__ is empty — no imports, no
           file access, no eval. Each action function validates its
           arguments, records the call in canonical string form, and
           optionally performs physical Win32 input.
        4. If exec() raises any exception, the real Python traceback is
           captured verbatim. Actions successfully recorded before the
           error are preserved — partial execution is supported.
        5. The canonical action list is forwarded to capture.py, which
           renders sandbox drawings and/or overlays visual marks and
           returns a screenshot. A "timestamp()" pseudo-action is always
           appended so capture.py renders the datetime watermark every turn.
        6. This file builds a Python-native feedback string for the VLM:
             - Success: ">>> OK: N actions executed."
             - Error:   the real traceback + "N actions executed before error."
             - No block: "SyntaxError: no ```python block found..."
           This feedback mimics a Python REPL, matching the VLM's training
           data and making error comprehension natural.
        7. The full result (executed, malformed, ignored, screenshot,
           feedback) is returned to main.py via stdout JSON.

    The pipeline data flow:
        main.py  ──stdin JSON──►  execute.py  ──stdin JSON──►  capture.py
                 ◄─stdout JSON──             ◄──stdout JSON──

SST GUARANTEE:
    This file NEVER modifies, stores, or re-emits the VLM text ("raw").
    It only READS it to extract the ```python code block. The raw text
    is owned by main.py and forwarded to the VLM as-is. Nothing in this
    file can affect the SST data path.

SANDBOX TRANSPARENCY:
    When sandbox=True, physical_execution is forced to False. Actions are
    still exec()'d — the namespace functions fire, record canonical strings,
    but skip the Win32 SendInput calls. The recorded actions go to capture.py
    which draws white shapes on the persistent BMP canvas. From the VLM's
    perspective, actions "happened" — the screenshot shows the result.

    One exception: if capture.py reports that an action was not actually
    applied to the canvas (e.g., type() with no prior click position),
    this file moves it from executed to malformed with a RuntimeError
    message so the feedback accurately reflects what is visible.

EXTENSIBILITY:
    Adding a new tool requires only: (1) define a function inside
    _make_namespace(), (2) add it to the ns dict. Python handles argument
    validation, type checking, and error messages automatically. For full
    Python environment access, remove "__builtins__": {} from the namespace.

FILE PIPELINE:
    INPUTS (stdin JSON from main.py):
        raw: str                  — prior VLM output text (read-only, for parsing)
        tools: dict[str, bool]    — tool allowlist
        execute: bool             — master gate (False = parse but don't execute)
        physical_execution: bool  — send real Win32 input events
        sandbox: bool             — if True, forces physical_execution=False
        sandbox_reset: bool       — passed through to capture.py
        width, height: int        — output screenshot dimensions
        marks: bool               — draw visual marks on screenshot

    OUTPUTS (stdout JSON to main.py):
        executed: list[str]       — canonical actions accepted AND applied
        malformed: list[str]      — Python tracebacks / RuntimeErrors
        ignored: list[str]        — screenshot() calls and gated actions
        wants_screenshot: bool    — True if VLM requested screenshot()
        screenshot_b64: str       — base64 PNG from capture.py
        feedback: str             — Python-native feedback string for VLM

RUNTIME:
    - Windows 11, Python 3.13+
    - Stdlib only (ctypes for Win32 SendInput)

"""

import ctypes
import ctypes.wintypes
import json
import re
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Final

# ---------------------------------------------------------------------------
# Physical input constants
# ---------------------------------------------------------------------------

_MOVE_STEPS: Final[int] = 20
_STEP_DELAY: Final[float] = 0.01
_CLICK_DELAY: Final[float] = 0.12

CAPTURE_SCRIPT: Final[Path] = Path(__file__).parent / "capture.py"

# ---------------------------------------------------------------------------
# SendInput structures
# ---------------------------------------------------------------------------

INPUT_MOUSE: Final[int] = 0
INPUT_KEYBOARD: Final[int] = 1
MOUSEEVENTF_LEFTDOWN: Final[int] = 0x0002
MOUSEEVENTF_LEFTUP: Final[int] = 0x0004
MOUSEEVENTF_RIGHTDOWN: Final[int] = 0x0008
MOUSEEVENTF_RIGHTUP: Final[int] = 0x0010
MOUSEEVENTF_MOVE: Final[int] = 0x0001
MOUSEEVENTF_ABSOLUTE: Final[int] = 0x8000
KEYEVENTF_KEYUP: Final[int] = 0x0002
KEYEVENTF_UNICODE: Final[int] = 0x0004

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _INPUTUNION)]


# ---------------------------------------------------------------------------
# Win32 lazy initialization
# ---------------------------------------------------------------------------

_user32: ctypes.WinDLL | None = None
_screen_w: int = 0
_screen_h: int = 0


def _init_win32() -> None:
    """Initialize Win32 handles. Called only when physical_execution=True."""
    global _user32, _screen_w, _screen_h
    if _user32 is not None:
        return
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
    shcore.SetProcessDpiAwareness(2)
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _screen_w = _user32.GetSystemMetrics(0)
    _screen_h = _user32.GetSystemMetrics(1)
    _user32.SendInput.argtypes = (ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int)
    _user32.SendInput.restype = ctypes.c_uint


# ---------------------------------------------------------------------------
# Win32 SendInput helpers
# ---------------------------------------------------------------------------

def _send_inputs(items: list[INPUT]) -> None:
    n = len(items)
    if n <= 0:
        return
    assert _user32 is not None
    arr = (INPUT * n)(*items)
    sent = _user32.SendInput(n, arr, ctypes.sizeof(INPUT))
    if sent != n:
        raise OSError(ctypes.get_last_error())


def _send_mouse(flags: int, abs_x: int | None = None, abs_y: int | None = None) -> None:
    i = INPUT()
    i.type = INPUT_MOUSE
    dx = 0
    dy = 0
    f = flags
    if abs_x is not None and abs_y is not None:
        dx = abs_x
        dy = abs_y
        f |= MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_MOVE
    i.u.mi = MOUSEINPUT(dx, dy, 0, f, 0, 0)
    _send_inputs([i])


def _send_unicode_text(text: str) -> None:
    items: list[INPUT] = []
    for ch in text:
        if ch == "\r":
            continue
        code = 0x000D if ch == "\n" else ord(ch)
        down = INPUT()
        down.type = INPUT_KEYBOARD
        down.u.ki = KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, 0)
        up = INPUT()
        up.type = INPUT_KEYBOARD
        up.u.ki = KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)
        items.append(down)
        items.append(up)
    _send_inputs(items)


# ---------------------------------------------------------------------------
# Coordinate mapping
# ---------------------------------------------------------------------------

def _to_px(v: int, dim: int) -> int:
    v = max(0, min(1000, v))
    return int((v / 1000) * dim)


def _to_abs_65535(x_px: int, y_px: int) -> tuple[int, int]:
    ax = int((x_px / max(1, _screen_w - 1)) * 65535)
    ay = int((y_px / max(1, _screen_h - 1)) * 65535)
    ax = max(0, min(65535, ax))
    ay = max(0, min(65535, ay))
    return ax, ay


def _cursor_pos() -> tuple[int, int]:
    assert _user32 is not None
    pt = ctypes.wintypes.POINT()
    _user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


# ---------------------------------------------------------------------------
# Physical input actions
# ---------------------------------------------------------------------------

def _smooth_move(tx_px: int, ty_px: int) -> None:
    sx, sy = _cursor_pos()
    dx, dy = tx_px - sx, ty_px - sy
    for i in range(_MOVE_STEPS + 1):
        t = i / _MOVE_STEPS
        t = t * t * (3.0 - 2.0 * t)  # smoothstep
        x = int(sx + dx * t)
        y = int(sy + dy * t)
        ax, ay = _to_abs_65535(x, y)
        _send_mouse(0, ax, ay)
        time.sleep(_STEP_DELAY)


def _mouse_click(down_flag: int, up_flag: int) -> None:
    _send_mouse(down_flag)
    time.sleep(0.02)
    _send_mouse(up_flag)


def _type_text(text: str) -> None:
    _send_unicode_text(text)


def _do_left_click(x: int, y: int) -> None:
    _smooth_move(_to_px(x, _screen_w), _to_px(y, _screen_h))
    time.sleep(_CLICK_DELAY)
    _mouse_click(MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)


def _do_right_click(x: int, y: int) -> None:
    _smooth_move(_to_px(x, _screen_w), _to_px(y, _screen_h))
    time.sleep(_CLICK_DELAY)
    _mouse_click(MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP)


def _do_double_left_click(x: int, y: int) -> None:
    _do_left_click(x, y)
    time.sleep(0.06)
    _do_left_click(x, y)


def _do_drag(x1: int, y1: int, x2: int, y2: int) -> None:
    _smooth_move(_to_px(x1, _screen_w), _to_px(y1, _screen_h))
    time.sleep(0.08)
    _send_mouse(MOUSEEVENTF_LEFTDOWN)
    time.sleep(0.06)
    _smooth_move(_to_px(x2, _screen_w), _to_px(y2, _screen_h))
    time.sleep(0.06)
    _send_mouse(MOUSEEVENTF_LEFTUP)


# ---------------------------------------------------------------------------
# Python block extraction
# ---------------------------------------------------------------------------

_FENCE_RE: Final[re.Pattern[str]] = re.compile(
    r"```python[ \t]*\n(.*?)```", re.DOTALL
)


def _extract_python_block(raw: str) -> str | None:
    """Extract content of the first ```python ... ``` fenced code block.

    Returns None if no fenced block is found.
    """
    m = _FENCE_RE.search(raw)
    if m:
        return m.group(1)
    return None


# ---------------------------------------------------------------------------
# Action namespace builder
# ---------------------------------------------------------------------------


def _make_namespace(
    tools: dict[str, bool],
    master_execute: bool,
    physical_execute: bool,
) -> tuple[dict[str, object], list[str], list[str], list[bool]]:
    """Build a restricted exec() namespace with action-recording functions.

    Returns (namespace, executed_list, ignored_list, wants_screenshot_flag).
    The lists are mutated in-place by the namespace functions during exec().
    wants_screenshot_flag is a single-element list used as a mutable bool.
    """
    executed: list[str] = []
    ignored: list[str] = []
    wants_screenshot: list[bool] = [False]

    def _gate(name: str) -> bool:
        """Return True if the action should be executed."""
        if not master_execute:
            return False
        if not tools.get(name, True):
            return False
        return True

    def left_click(x: int, y: int) -> None:
        if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            raise TypeError(
                f"left_click(x, y) requires numbers, got ({type(x).__name__}, {type(y).__name__})"
            )
        canon = f"left_click({int(x)}, {int(y)})"
        if not _gate("left_click"):
            ignored.append(canon)
            return
        if physical_execute:
            _do_left_click(int(x), int(y))
        executed.append(canon)

    def right_click(x: int, y: int) -> None:
        if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            raise TypeError(
                f"right_click(x, y) requires numbers, got ({type(x).__name__}, {type(y).__name__})"
            )
        canon = f"right_click({int(x)}, {int(y)})"
        if not _gate("right_click"):
            ignored.append(canon)
            return
        if physical_execute:
            _do_right_click(int(x), int(y))
        executed.append(canon)

    def double_left_click(x: int, y: int) -> None:
        if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            raise TypeError(
                f"double_left_click(x, y) requires numbers, got ({type(x).__name__}, {type(y).__name__})"
            )
        canon = f"double_left_click({int(x)}, {int(y)})"
        if not _gate("double_left_click"):
            ignored.append(canon)
            return
        if physical_execute:
            _do_double_left_click(int(x), int(y))
        executed.append(canon)

    def drag(x1: int, y1: int, x2: int, y2: int) -> None:
        for arg_name, v in [("x1", x1), ("y1", y1), ("x2", x2), ("y2", y2)]:
            if not isinstance(v, (int, float)):
                raise TypeError(
                    f"drag() argument '{arg_name}' must be a number, got {type(v).__name__}"
                )
        canon = f"drag({int(x1)}, {int(y1)}, {int(x2)}, {int(y2)})"
        if not _gate("drag"):
            ignored.append(canon)
            return
        if physical_execute:
            _do_drag(int(x1), int(y1), int(x2), int(y2))
        executed.append(canon)

    def type_(text: str) -> None:
        if not isinstance(text, str):
            raise TypeError(
                f"type() requires a string argument, got {type(text).__name__}"
            )
        canon = f"type({json.dumps(text)})"
        if not _gate("type"):
            ignored.append(canon)
            return
        if physical_execute:
            _type_text(text)
        executed.append(canon)

    def click(x: int, y: int) -> None:
        """Alias for left_click."""
        left_click(x, y)

    def screenshot() -> None:
        wants_screenshot[0] = True
        ignored.append("screenshot()")

    ns: dict[str, object] = {
        "left_click": left_click,
        "right_click": right_click,
        "double_left_click": double_left_click,
        "drag": drag,
        "type": type_,
        "click": click,
        "screenshot": screenshot,
        "__builtins__": {},
    }
    return ns, executed, ignored, wants_screenshot


# ---------------------------------------------------------------------------
# Feedback builder — Python-native output for the VLM
# ---------------------------------------------------------------------------

def _build_feedback(
    executed: list[str],
    malformed: list[str],
    no_block: bool,
) -> str:
    """Build a Python-native feedback string for the VLM.

    The feedback mimics what a Python REPL would show:
    - On success: ">>> OK: N actions executed."
    - On error:   the traceback, then "N actions executed before error."
    - On no block: a SyntaxError-style message.
    """
    parts: list[str] = []

    if no_block:
        parts.append(
            'SyntaxError: no ```python block found in output. '
            'Wrap your tool calls in ```python ... ```'
        )
        return "\n".join(parts)

    if malformed:
        # The traceback itself is the primary feedback
        for tb in malformed:
            parts.append(tb)
        n = len(executed)
        if n > 0:
            parts.append(f"\n{n} action{'s' if n != 1 else ''} executed before error.")
        else:
            parts.append("\n0 actions executed.")
        return "\n".join(parts)

    # Pure success
    n = len(executed)
    if n > 0:
        parts.append(f">>> OK: {n} action{'s' if n != 1 else ''} executed.")
    else:
        parts.append(">>> OK: 0 actions executed (empty ```python block).")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Capture subprocess
# ---------------------------------------------------------------------------

def _run_capture(
    actions: list[str],
    width: int,
    height: int,
    marks: bool,
    sandbox: bool,
    sandbox_reset: bool,
) -> tuple[str, list[str]]:
    """Call capture.py and return (screenshot_b64, applied_actions).

    capture.py returns JSON: {"screenshot_b64": str, "applied": list[str]}
    The "applied" list tells us which actions were actually rendered on the
    canvas. On failure: returns ("", actions) as fallback.
    """
    payload = json.dumps(
        {
            "actions": actions,
            "width": width,
            "height": height,
            "marks": marks,
            "sandbox": sandbox,
            "sandbox_reset": sandbox_reset,
        }
    )
    r = subprocess.run(
        [sys.executable, str(CAPTURE_SCRIPT)],
        input=payload,
        capture_output=True,
        text=True,
    )

    if r.returncode != 0:
        sys.stderr.write(f"[execute] capture.py failed (rc={r.returncode})\n")
        if r.stderr:
            sys.stderr.write(f"[execute] capture.py stderr:\n{r.stderr[:1000]}\n")
        sys.stderr.flush()

    if not r.stdout:
        sys.stderr.write("[execute] capture.py returned empty stdout\n")
        sys.stderr.flush()
        return "", actions

    try:
        obj = json.loads(r.stdout)
        b64 = str(obj.get("screenshot_b64", ""))
        applied = obj.get("applied", actions)
        if not isinstance(applied, list):
            applied = actions
        return b64, [str(a) for a in applied]
    except json.JSONDecodeError:
        sys.stderr.write(
            f"[execute] capture.py produced invalid JSON: {r.stdout[:200]!r}\n"
        )
        sys.stderr.flush()
        return "", actions


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    request = json.loads(sys.stdin.read() or "{}")
    raw = str(request.get("raw", ""))
    tools: dict[str, bool] = (
        request.get("tools", {})
        if isinstance(request.get("tools", {}), dict)
        else {}
    )
    master_execute = bool(request.get("execute", True))
    width = int(request.get("width", 0))
    height = int(request.get("height", 0))
    marks = bool(request.get("marks", True))

    sandbox = bool(request.get("sandbox", False))
    sandbox_reset = bool(request.get("sandbox_reset", False))

    physical_execute = bool(request.get("physical_execution", False))
    if sandbox:
        physical_execute = False

    if physical_execute:
        _init_win32()

    malformed: list[str] = []
    no_block = False

    # --- Extract the ```python block ---
    code = _extract_python_block(raw)

    if code is None:
        # No fenced block found
        ns, executed, ignored, wants_screenshot = _make_namespace(
            tools, master_execute, physical_execute,
        )
        no_block = True
    else:
        # Build namespace and exec the code
        ns, executed, ignored, wants_screenshot = _make_namespace(
            tools, master_execute, physical_execute,
        )
        try:
            exec(code, ns)
        except Exception:
            # Capture the real Python traceback — best possible feedback
            tb = traceback.format_exc()
            malformed.append(tb.strip())

    # --- Capture screenshot and reconcile executed vs actually-applied ---
    # Always include timestamp() so capture.py renders the datetime watermark.
    # Also include screenshot() if VLM requested it (for backward compat).
    mark_only: list[str] = ["timestamp()"]
    if wants_screenshot[0]:
        mark_only.append("screenshot()")
    all_for_capture = executed + mark_only
    screenshot_b64, applied = _run_capture(
        all_for_capture, width, height, marks, sandbox, sandbox_reset,
    )

    # In sandbox mode, capture.py reports which actions it actually rendered.
    # If an action was "executed" here but NOT applied by capture.py (e.g.
    # type() with no cursor position), move it to malformed with a clear
    # reason so the VLM understands why it didn't work.
    # Mark-only actions are never in 'executed', so no reconciliation needed.
    if sandbox:
        applied_set = set(applied)
        actually_executed = [a for a in executed if a in applied_set]
        not_applied = [a for a in executed if a not in applied_set]
        if not_applied:
            for a in not_applied:
                malformed.append(
                    f"RuntimeError: {a} had no visible effect "
                    "(type() requires a prior left_click() to set cursor position)"
                )
            executed = actually_executed

    # Build the Python-native feedback string
    feedback = _build_feedback(executed, malformed, no_block)

    sys.stdout.write(
        json.dumps(
            {
                "executed": executed,
                "malformed": malformed,
                "ignored": ignored,
                "wants_screenshot": wants_screenshot[0],
                "screenshot_b64": screenshot_b64,
                "feedback": feedback,
            }
        )
    )
    sys.stdout.flush()


if __name__ == "__main__":
    main()
