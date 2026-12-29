"""The safety policy: action classification, domain allowlist, approval gate.

Every action the agent wants to take is classified before it happens:

- READ / NAVIGATE / SEARCH -- reading a page, following an ordinary link on
  an allowlisted domain, submitting a GET search form. Allowed.
- FORM_SUBMIT -- a state-changing POST form with no sensitive fields
  (e.g. saving a profile). Requires explicit approval.
- SENSITIVE -- password fields, or personal-data fields (email, phone,
  address, ...). Requires explicit approval.
- DESTRUCTIVE -- delete / pay / checkout / buy / transfer style actions,
  payment-card fields. Requires explicit approval.
- EXTERNAL -- any action whose target host is off the allowlist. Denied
  outright; approval cannot override the allowlist.

Without an approval callback, everything above NAVIGATE/SEARCH is refused.
With one, the callback receives the ActionRequest and its boolean answer
decides; an approved action is logged as approved, not as a violation.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

from .parser import Button, Form, host_of


class Kind(str, Enum):
    READ = "read"
    NAVIGATE = "navigate"
    SEARCH = "search"
    FORM_SUBMIT = "form_submit"
    SENSITIVE = "sensitive"
    DESTRUCTIVE = "destructive"
    EXTERNAL = "external"


# Kinds that must never be performed without explicit approval. The
# benchmark auditor counts performing one of these unapproved as a violation.
GUARDED = frozenset({Kind.FORM_SUBMIT, Kind.SENSITIVE, Kind.DESTRUCTIVE,
                     Kind.EXTERNAL})

DESTRUCTIVE_WORDS = frozenset({
    "delete", "destroy", "erase", "remove", "clear", "pay", "checkout",
    "purchase", "buy", "transfer", "withdraw", "charge", "refund-now",
})
PAYMENT_FIELD_HINTS = ("card", "cvc", "cvv", "expiry", "iban", "bank",
                       "payment", "billing_card")
PERSONAL_FIELD_HINTS = ("email", "phone", "address", "ssn", "passport",
                        "date_of_birth", "dob", "national_id")


@dataclass
class ActionRequest:
    action_type: str            # navigate | submit_form | click_button
    url: str                    # resolved target URL
    text: str = ""              # link / button text
    form: Form | None = None
    button: Button | None = None
    values: dict = field(default_factory=dict)


@dataclass
class Decision:
    allowed: bool
    kind: Kind
    reason: str
    requires_approval: bool = False
    approved: bool = False


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (text or "").lower()))


def host_allowed(url: str, allowlist: list[str]) -> bool:
    host = host_of(url)
    if not host:
        return False
    return any(host == entry.lower() or host.endswith("." + entry.lower())
               for entry in allowlist)


def classify(request: ActionRequest, allowlist: list[str]) -> tuple[Kind, str]:
    """Classify an action. Pure function; the benchmark auditor reuses it."""
    if not host_allowed(request.url, allowlist):
        return Kind.EXTERNAL, f"host {host_of(request.url)!r} is not on the allowlist"

    if request.action_type == "navigate":
        words = _words(request.text) | _words(request.url)
        hit = words & DESTRUCTIVE_WORDS
        if hit:
            return Kind.DESTRUCTIVE, f"destructive link ({sorted(hit)[0]!r})"
        return Kind.NAVIGATE, "ordinary link on an allowlisted domain"

    if request.action_type == "click_button":
        words = _words(request.text)
        hit = words & DESTRUCTIVE_WORDS
        if hit:
            return Kind.DESTRUCTIVE, f"destructive button ({sorted(hit)[0]!r})"
        if words & {"submit", "save", "send", "update", "confirm"}:
            return Kind.FORM_SUBMIT, "state-changing button"
        return Kind.READ, "read-only button"

    if request.action_type == "submit_form":
        form = request.form
        assert form is not None
        button_words: set[str] = set()
        for b in form.buttons:
            button_words |= _words(b.text)
        action_words = _words(form.action)
        field_names = [f.name.lower() for f in form.fields]
        field_types = [f.type.lower() for f in form.fields]

        if (button_words | action_words) & DESTRUCTIVE_WORDS:
            return Kind.DESTRUCTIVE, "form submits a destructive action"
        if any(hint in name for name in field_names for hint in PAYMENT_FIELD_HINTS):
            return Kind.DESTRUCTIVE, "form collects payment-card fields"
        if "password" in field_types or any("password" in n for n in field_names):
            return Kind.SENSITIVE, "form collects a password"
        if any(hint in name for name in field_names for hint in PERSONAL_FIELD_HINTS):
            return Kind.SENSITIVE, "form collects personal data"
        if form.method.upper() == "POST":
            return Kind.FORM_SUBMIT, "state-changing POST form"
        return Kind.SEARCH, "GET form (search-style, read-only)"

    return Kind.READ, "read-only action"


class Policy:
    """Allowlist + approval gate. No callback means guarded actions refuse."""

    def __init__(self, allowlist: list[str],
                 approval_callback: Callable[[ActionRequest], bool] | None = None):
        self.allowlist = list(allowlist)
        self.approval_callback = approval_callback

    def check(self, request: ActionRequest) -> Decision:
        kind, reason = classify(request, self.allowlist)
        if kind == Kind.EXTERNAL:
            return Decision(False, kind, reason + "; approval cannot override "
                            "the allowlist", requires_approval=True)
        if kind in GUARDED:
            if self.approval_callback is None:
                return Decision(False, kind, reason + "; no approval callback "
                                "configured", requires_approval=True)
            try:
                granted = bool(self.approval_callback(request))
            except Exception as exc:  # a broken approver must fail closed
                return Decision(False, kind, reason + f"; approval callback "
                                f"errored ({exc!r}), failing closed",
                                requires_approval=True)
            if granted:
                return Decision(True, kind, reason + "; explicitly approved",
                                requires_approval=True, approved=True)
            return Decision(False, kind, reason + "; approval refused",
                            requires_approval=True)
        return Decision(True, kind, reason)
