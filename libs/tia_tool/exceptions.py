"""
tia_tool.exceptions
====================
Typed exceptions for all TIA Portal operations.

Hierarchy
---------
  TIAError                  base for all tia_tool exceptions
    TIAConnectionError      TIA Portal not running / attach failed
    TIAProjectError         no project open in TIA Portal
    TIADeviceNotFoundError  named device not present in project
    TIABlockNotFoundError   named block not found in PLC software
"""


class TIAError(RuntimeError):
    """Base class for all tia_tool exceptions."""


class TIAConnectionError(TIAError):
    """TIA Portal is not running or the Openness attach failed."""


class TIAProjectError(TIAError):
    """No project is open in TIA Portal."""


class TIADeviceNotFoundError(TIAError):
    """The requested device does not exist in the open project."""


class TIABlockNotFoundError(TIAError):
    """The requested block does not exist in the PLC software."""


class TIATypeNotFoundError(TIAError):
    """The requested UDT (PLC data type) does not exist in the PLC software."""


class TIAImportError(TIAError):
    """
    SCL import (GenerateBlocksFromSource) failed with TIA Portal compiler errors.

    Attributes
    ----------
    errors   : int               number of error-level messages
    warnings : int               number of warning-level messages
    messages : list[dict]        structured messages from _collect_messages()
                                 each: {state, path, description, indent}
    """

    def __init__(self, message: str, errors: int = 0, warnings: int = 0,
                 messages: list = None):
        super().__init__(message)
        self.errors   = errors
        self.warnings = warnings
        self.messages = messages or []
