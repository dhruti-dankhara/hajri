from decimal import Decimal


def rupees(amount):
    """Indian grouping, and paise only when there are any: 120000 gives 1,20,000."""
    whole, paise = f"{Decimal(amount):.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    while head:
        head, tail = head[:-2], f"{head[-2:]},{tail}"
    return tail if paise == "00" else f"{tail}.{paise}"
