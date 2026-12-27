"""AI_StackChan_Ex (ronron-gh/AI_StackChan_Ex), a successor of AI_StackChan2.

Independent implementation of what its build for CoreS3 with separate speech recognition,
LLM and speech synthesis (``m5stack-cores3``) shows to the outside, written with reference
to the published source code (3e52c1b). No firmware source code or page is copied.
"""

from .app import create_ex_app
from .robot import DEFAULT_MODEL, Robot

__all__ = ["DEFAULT_MODEL", "Robot", "create_ex_app"]
