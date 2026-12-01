import shutil

from ..agent import get_backend, resolve_backend
from .run import RunError


def require_backend(name=None):
    backend_class = get_backend(name)
    if backend_class is None:
        raise RunError("backend not implemented: {0}".format(resolve_backend(name)))
    if shutil.which(backend_class.executable) is None:
        raise RunError("{0} not found".format(backend_class.executable))
