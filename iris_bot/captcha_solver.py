"""CAPTCHA step, kept separate from form-filling, PDF printing and Excel logic.

IRIS's CAPTCHA is FBR's control against automated bulk lookups. This project does not defeat it:
the bot fills everything else and a person reads the 6 digits. This module isolates that hand-off so
the rest of the bot never deals with the CAPTCHA image.

It shows the current CAPTCHA image in the default image viewer and reads the digits from the terminal.
Return "" to signal "refresh and show me a new one"; return "skip" to give up on the row.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

PROMPT = (
    "\n  Type the 6 digits you see in the CAPTCHA window"
    "\n    Enter  = blank  -> refresh the image and try again"
    "\n    'skip' = give up on this row"
    "\n  CAPTCHA> "
)


def read_captcha(image_bytes: bytes, attempt: int, max_attempts: int, *, show_image=True) -> str:
    """Ask the operator for the CAPTCHA text. Pure I/O; no image recognition."""
    if show_image:
        _open_image(image_bytes)
    print(f"  CAPTCHA attempt {attempt} of {max_attempts}.")
    answer = input(PROMPT).strip()
    if answer.lower() == "skip":
        return "skip"
    return "".join(ch for ch in answer if ch.isdigit())


def _open_image(image_bytes: bytes) -> None:
    """Write the PNG to a temp file and open it with the OS image viewer. Best-effort."""
    try:
        path = Path(tempfile.gettempdir()) / "iris_captcha.png"
        path.write_bytes(image_bytes)
        import subprocess
        import sys
        # Pass the path as an argument (no shell), so it can never be interpreted as a command.
        if sys.platform.startswith("win"):
            import os
            os.startfile(path)  # noqa: S606 - a local PNG this process just wrote
        elif sys.platform == "darwin":
            subprocess.run(["open", str(path)], check=False)
        else:
            subprocess.run(["xdg-open", str(path)], check=False)
    except Exception as e:  # never let the viewer break the run; the digits can still be typed from the browser
        print(f"  (could not open CAPTCHA image automatically: {e}; read it from the browser window)")
