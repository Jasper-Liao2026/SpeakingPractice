"""宿主只接受固定错误码。"""


class Rejected(Exception):
    def __init__(self, code: str = "cancelled"):
        self.code = code
