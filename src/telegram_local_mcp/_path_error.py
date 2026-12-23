"""Common, sanitized state-access error for both platform backends."""


class PathError(RuntimeError):
    def __init__(self, code: str = "unsafe_state_path"):
        self.code = code
        super().__init__(code)
