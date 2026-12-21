"""
tia_tool
========
Unified TIA Portal interface.

    from tia_tool import TIA

    tia = TIA()
    tia.use("TEST_01")          # set active project (or auto-detect)

    scl = tia.read("core_mtcp") # read a block
    tia.write(my_scl)           # write a block
    tia.compile()               # compile

    # Callable style
    tia("sync")                 # re-export all blocks from TIA Portal
    tia("index")                # list blocks without loading SCL
"""

import logging

from tia_tool.tia import TIA
from tia_tool.exceptions import (
    TIAError,
    TIAConnectionError,
    TIAProjectError,
    TIADeviceNotFoundError,
    TIABlockNotFoundError,
)

__all__ = [
    "TIA",
    "TIAError",
    "TIAConnectionError",
    "TIAProjectError",
    "TIADeviceNotFoundError",
    "TIABlockNotFoundError",
]

# Library-level logger — callers configure their own handlers
logging.getLogger("tia_tool").addHandler(logging.NullHandler())
