"""Old name of the `tokendiff` package: `import token_harness.x` gives the module `tokendiff.x`.

The finder hands back the already-imported `tokendiff` modules rather than loading the files again,
so both names share one module object and its state.
"""

import importlib
import importlib.abc
import importlib.util
import sys

import tokendiff

OLD, NEW = __name__, tokendiff.__name__


class _Alias(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path=None, target=None):
        if name.startswith(OLD + "."):
            return importlib.util.spec_from_loader(name, self)
        return None

    def create_module(self, spec):
        return importlib.import_module(NEW + spec.name.removeprefix(OLD))

    def exec_module(self, module):
        pass


sys.meta_path.insert(0, _Alias())
sys.modules[OLD] = tokendiff
