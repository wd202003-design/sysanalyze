# SPDX-License-Identifier: MIT
def refund(status, paid):
    if status == "shipped":
        return 0
    return paid


def median(values):
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def dispatch(handlers, event):
    return handlers[event.kind](event)
