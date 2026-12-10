"""Set CI build options in a disposable checkout, preserving other settings."""
import re
import sys
from pathlib import Path

if len(sys.argv) != 2 or sys.argv[1] not in {"0", "1"}:
    raise SystemExit("Usage: python3 scripts/configure_ci.py 0|1")

path = Path("firmware/main/config.h")
text = path.read_text()
mode = sys.argv[1]
# Build real GPIO code with all LEDs and production-duration settings.
settings = {"SIMULATE_SENSORS": mode, "USE_GREEN_LED": "1",
            "USE_AMBER_LED": "1", "USE_RED_LED": "1",
            "DEMO_AUTO_CHECKOUT": mode, "DEMO_SHORT_LOANS": mode}
for name, value in settings.items():
    text, count = re.subn(rf"(?m)^(\s*#define[ \t]+{name}[ \t]+)[01]\b", rf"\g<1>{value}", text)
    if count != 1:
        raise SystemExit(f"Expected exactly one definition of {name}; found {count}")
path.write_text(text)
