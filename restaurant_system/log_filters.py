from logging import Filter
import re


class HidePasswordResetLinks(Filter):
    def filter(self, record):
        return re.search(r'/account/reset/[^/\s]+/[^/\s]+', record.getMessage()) is None
