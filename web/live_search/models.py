from dataclasses import dataclass, field


@dataclass
class LiveSearchResult:
    title: str
    author: str = ""
    publisher: str = ""
    library_code: str = ""
    library_name: str = ""
    library_short: str = ""
    platform: str = ""
    provider: str = ""
    image_url: str = ""
    image_candidates: list = field(default_factory=list)
    isbn: str = ""
    detail_url: str = ""
    service_type: str = ""
    identifiers: dict = field(default_factory=dict)
    # {total, loaned, reserved} read from the search page itself (live_search/loan.py); None when not shown.
    loan: dict | None = None

    def as_dict(self):
        return {
            "title": self.title,
            "author": self.author,
            "publisher": self.publisher,
            "library_code": self.library_code,
            "library_name": self.library_name,
            "library_short": self.library_short,
            "platform": self.platform,
            "provider": self.provider,
            "image_url": self.image_url,
            "image_candidates": list(self.image_candidates or []),
            "isbn": self.isbn,
            "detail_url": self.detail_url,
            "service_type": self.service_type,
            "identifiers": dict(self.identifiers or {}),
            "loan": dict(self.loan) if self.loan else None,
        }


class IncompleteResults(list):
    """Books a library returned before its time ran out, with more it did not send (later pages)."""

    incomplete = True
