from contextvars import ContextVar

# A ContextVar is like a global variable that is private to the current request
# (or thread, or async task). Two requests handled at the same time never see
# each other's values.
_context = ContextVar("audit_context", default=None)


def set_context(**values):
    return _context.set(values)


def reset_context(token):
    _context.reset(token)


def get_context():
    return _context.get() or {}
