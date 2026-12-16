"""Loan counts that owned-copy libraries already put in their search answers.

Each library entry of a search result may carry ``loan: {total, loaned,
reserved}``. The numbers come from the page the search already fetched, read
with the same rules as the detail status check (adapters/status_parsers.py),
so no library is asked anything extra. When a page does not show the numbers
plainly, no ``loan`` is attached and the book counts as unknown.

The rule matches library_status.js ``availability``: a library can lend now
when it holds more copies than are out and nobody is waiting. A subscription
library, or a 구독형 item in an owned library's answer, always reads now; more
copies out than held is not trusted as "out" and counts as unknown. A book is "yes" when any library says yes, "no"
only when every library gave numbers and all are out, otherwise "unknown".
"""

from lxml import html as lxml_html

from adapters.status_parsers import (
    _bookcube_counts,
    _class_nodes,
    _gangnam_counts,
    _nearest_class,
    explicit_counts,
    is_subscription_record,
    parse_eunpyeong_status,
    parse_kyobo_status,
    yes24_stat_counts,
)

SUBSCRIPTION = "Subscription"


def loan_counts(status):
    """{total, loaned, reserved} from a status parser's answer, or None."""
    if not isinstance(status, dict):
        return None
    total = status.get("total", status.get("owned"))
    values = {"total": total, "loaned": status.get("loaned"), "reserved": status.get("reserved")}
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in values.values()):
        return None
    if status.get("subscription") is True:
        values["subscription"] = True
    return values


def owned(config: dict) -> bool:
    return (config or {}).get("service_type") != SUBSCRIPTION


def _safe(read):
    def wrapped(*args):
        try:
            return loan_counts(read(*args))
        except (ValueError, TypeError, AttributeError, lxml_html.etree.ParserError):
            return None
    return wrapped


@_safe
def kyobo_node_loan(node):
    # "[ 대출 : 1/3 예약 : 0 ]" inside the book's own <p class="use">.
    uses = [use for use in node.xpath(".//p[contains(concat(' ',normalize-space(@class),' '),' use ')]")]
    if len(uses) != 1:
        return None
    return parse_kyobo_status(lxml_html.tostring(uses[0], encoding="unicode"))


@_safe
def yes24_node_loan(node):
    # "보유 1 · 대출 0 · 예약 0" in the book's own <div class="stat">.
    stats = [stat for stat in _class_nodes(node, "div", "stat") if _nearest_class(stat, "bx") is node]
    return yes24_stat_counts(stats[0]) if len(stats) == 1 else None


@_safe
def bookcube_node_loan(node):
    # "대출 0/1 · 예약 0" in the book's own <ul class="i2">.
    blocks = [block for block in _class_nodes(node, "ul", "i2") if _nearest_class(block, "item") is node]
    return _bookcube_counts(blocks[0]) if len(blocks) == 1 else None


@_safe
def gangnam_node_loan(node):
    # "보유 3 · 대출 0 · 예약 0" in one of the book's <div class="current"> blocks.
    blocks = [block for block in _class_nodes(node, "div", "current") if _nearest_class(block, "book") is node]
    return _gangnam_counts(blocks)


@_safe
def eunpyeong_item_loan(item):
    # copys / loanCnt / reserveCnt. A copy count must be given; unlimited titles stay unknown.
    if not isinstance(item, dict) or item.get("unlimitCopysYn") == "Y":
        return None
    if explicit_counts(item, {"copys": "total", "loanCnt": "loaned", "reserveCnt": "reserved"}) is None:
        return None
    return parse_eunpyeong_status(item)


@_safe
def seoul_item_loan(item):
    # loanCnt here is the all-time count; the current one is currentLoanCount.
    return _with_subscription(item, explicit_counts(
        item, {"copys": "total", "currentLoanCount": "loaned", "currentResvCount": "reserved"}))


def _with_subscription(item, counts):
    if counts is not None and is_subscription_record(item):
        counts["subscription"] = True
    return counts


@_safe
def sen_item_loan(item):
    if not isinstance(item, dict) or item.get("unlimitCopysYn") == "Y":
        return None
    return _with_subscription(item, explicit_counts(
        item, {"copys": "total", "loanCount": "loaned", "resvCount": "reserved"}))


def library_loan_state(library: dict) -> str:
    if not isinstance(library, dict):
        return "unknown"
    if library.get("service_type") == SUBSCRIPTION:
        return "yes"
    loan = loan_counts(library.get("loan"))
    if loan and loan.get("subscription"):
        return "yes"  # 구독형 자료: copies are not a limit
    # More out than held is not a plain owned-copy count: never call it "out".
    if not loan or loan["total"] <= 0 or loan["loaned"] > loan["total"]:
        return "unknown"
    return "yes" if loan["total"] > loan["loaned"] and loan["reserved"] == 0 else "no"


def book_loan_state(book: dict) -> str:
    states = [library_loan_state(library) for library in (book or {}).get("libraries") or []]
    if "yes" in states:
        return "yes"
    if not states or "unknown" in states:
        return "unknown"
    return "no"


def lendable_or_unknown(book: dict) -> bool:
    """Kept when "대출 가능만" is on: everything except books confirmed out everywhere."""
    return book_loan_state(book) != "no"
