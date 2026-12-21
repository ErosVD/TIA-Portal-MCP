"""
tia_tool configuration
======================
All environment-specific constants in one place.
Edit this file when the TIA Portal installation or folder layout changes.

Portability
-----------
tia_tool is portable — copy the whole folder and adjust the three lines
below to match the target machine. Everything else is pure Python.

Checklist when moving to a new machine
---------------------------------------
1. pip install pythonnet
2. Edit TIA_VERSION, TIA_API_PATH, TIA_BIN_PATH below to match the
   TIA Portal version and installation path on the new machine.
3. That's it. Project data in tia_tool/projects/ travels with the folder.

TIA Portal path pattern (adjust version number as needed)
----------------------------------------------------------
  V18  C:\\Program Files\\Siemens\\Automation\\Portal V18\\...
  V19  C:\\Program Files\\Siemens\\Automation\\Portal V19\\...
  V20  C:\\Program Files\\Siemens\\Automation\\Portal V20\\...
  V21  C:\\Program Files\\Siemens\\Automation\\Portal V21\\...  <- current

Constraints
-----------
- Windows only (TIA Portal is Windows-only).
- TIA Portal must be installed and licensed on the target machine.
- pythonnet is the only pip dependency (interfaces with the .NET Openness API).
"""

import os
from pathlib import Path

# ── TIA Portal installation ────────────────────────────────────────
TIA_VERSION  = "V21"
TIA_API_PATH = r"C:\Program Files\Siemens\Automation\Portal V21\PublicAPI\V21\net48"
TIA_BIN_PATH = r"C:\Program Files\Siemens\Automation\Portal V21\Bin\PublicAPI"

# Master secret used by disable_security() on new devices.
# NEVER hardcode this. Read it from the environment (see .env.example).
# If unset, disable_security() will require the secret to be passed explicitly.
TIA_MASTER_SECRET = os.environ.get("TIA_MASTER_SECRET")

# ── Tool storage ───────────────────────────────────────────────────
TOOL_ROOT     = Path(__file__).parent          # tia_tool/
PROJECTS_ROOT = TOOL_ROOT / "projects"         # tia_tool/projects/

# ── Per-project folder layout (relative to project root) ──────────
XML_SUBDIR   = "xml"          # raw TIA Portal XML exports
SCL_SUBDIR   = "scl"          # pre-processed SCL mirror (read-only for Claude)
DRAFT_SUBDIR = "store_draft"  # SCL drafts pending commit to TIA Portal
RAW_SUBDIR   = "raw"          # last committed raw SCL (used for meaningful diffs)
