"""Make the pure-logic modules importable without Home Assistant installed.

Importing ``custom_components.buienwatch`` normally would run its
``__init__.py``, which needs ``homeassistant``. Instead, register the
directory under a stand-in package name so only ``api``/``helpers``/``const``
(which have no Home Assistant imports) get loaded, and stub ``aiohttp`` if it
isn't installed — nothing here performs real HTTP.
"""
import sys
import types
from pathlib import Path

try:
    import aiohttp  # noqa: F401
except ImportError:
    stub = types.ModuleType("aiohttp")
    stub.ClientTimeout = lambda **kwargs: None
    stub.ClientSession = object
    stub.ClientError = Exception
    sys.modules["aiohttp"] = stub

package = types.ModuleType("buienwatch_pure")
package.__path__ = [
    str(Path(__file__).resolve().parent.parent / "custom_components" / "buienwatch")
]
sys.modules["buienwatch_pure"] = package
