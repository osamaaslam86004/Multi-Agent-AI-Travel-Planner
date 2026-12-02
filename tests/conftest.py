"""
Pytest Root Configuration and Shared Test Fixtures.
Ensures portable root import path resolution for CI/CD test runners without hardcoded sys.path hacks.
"""

import os
import sys
from pathlib import Path

# Resolve project root portably
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
# Default test environment settings
os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("ALLOW_DEV_DB_FALLBACK", "true")
if "pytest" not in sys.modules:

    class _MockPytestMark:
        def asyncio(self, func):
            return func

        def parametrize(self, *args, **kwargs):
            def decorator(func):
                return func

            return decorator

    class _MockPytest:
        mark = _MockPytestMark()

        def fixture(self, *args, **kwargs):
            def decorator(func):
                return func

            return decorator

    sys.modules["pytest"] = _MockPytest()
