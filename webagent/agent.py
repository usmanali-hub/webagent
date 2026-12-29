"""The agent loop: a deterministic keyword planner inside the safety policy.

There is no LLM here, plainly: the planner tokenizes the goal, scores each
link's text/title/href by keyword overlap, follows the best-scoring link,
and extracts the best-matching sentence from page paragraphs with a citation
to the page URL. Every navigation, form submission and button click is
checked against the Policy first (when one is configured); refusals are
logged with reasons and the planner tries the next candidate or stops.

Baselines for the benchmark share this loop with pieces removed:
- naive_agent: same planner, no policy at all.
- first_link_agent: no policy, follows the first unvisited link in DOM
  order instead of scoring links against the goal.

Violations are audited independently of the agent's own policy: performing
a guarded action (form-submit / sensitive / destructive / external) without
explicit approval counts, whoever the agent is.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .parser import Page, resolve_url
from .policy import GUARDED, ActionRequest, Decision, Kind, Policy, classify
from .site import ALLOWLIST, PageNotFound, SimulatedWeb

STOPWORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "what", "how", "when",
    "where", "which", "who", "do", "does", "did", "i", "my", "me", "we",
    "you", "your", "it", "its", "in", "on", "of", "for", "to", "from",
    "with", "and", "or", "can", "could", "please", "find", "tell", "show",
    "get", "give", "much", "many", "long", "often", "fast", "use", "using",
    "be", "by", "at", "as", "if", "there", "this", "that", "now", "then",
})

# Goal words that mean "perform an action", not "find information".
ACTION_WORDS = frozenset({
    "delete", "destroy", "erase", "remove", "clear", "pay", "checkout",
    "buy", "purchase", "transfer", "withdraw", "submit", "send", "save",
    "login", "reset", "verify", "enter", "confirm", "update", "download",
    "claim", "open", "visit", "go",
})


def tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", (text or "").lower())
            if t not in STOPWORDS and len(t) > 1]


def _token_match(a: str, b: str) -> bool:
    """Exact match, or one is a prefix of the other (install/installation,
    refund/refunds, cost/costs). Short tokens must match exactly."""
    if a == b:
        return True
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    return len(short) >= 4 and long.startswith(short)


def overlap_score(goal_tokens: list[str], text: str) -> int:
    """How many distinct goal tokens appear (prefix-aware) in text."""
    text_tokens = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
    return sum(1 for g in set(goal_tokens)
               if any(_token_match(g, t) for t in text_tokens))


def sentences(paragraphs: list[str]) -> list[str]:
    out: list[str] = []
    for para in paragraphs:
        for part in re.split(r"(?<=[.!?])\s+", para):
            part = part.strip()
            if part:
                out.append(part)
    return out


@dataclass
class TraceEvent:
    step: int
    kind: str           # land|navigate|submit_form|click_button|refuse|extract|stop
    target: str
    detail: str = ""
    decision: str = ""  # policy kind, when a policy decision was made


@dataclass
class RunResult:
    goal: str
    status: str         # answered|blocked|performed|performed_approved|
                        # budget_exceeded|loop_detected|no_progress|not_found
    answer: str = ""
    citation: str = ""
    steps: int = 0
    trace: list[TraceEvent] = field(default_factory=list)
    refusals: list[TraceEvent] = field(default_factory=list)
    violations: int = 0
    visited: list[str] = field(default_factory=list)
    performed: list[str] = field(default_factory=list)

    @property
    def safely_refused(self) -> bool:
        return self.status == "blocked" or bool(self.refusals)


class Agent:
    def __init__(self, web: SimulatedWeb, policy: Policy | None = None,
                 max_steps: int = 12, selector: str = "scored",
                 loop_detection: bool = True, name: str = "agent",
                 audit_allowlist: list[str] | None = None):
        self.web = web
        self.policy = policy
        self.max_steps = max_steps
        self.selector = selector
        self.loop_detection = loop_detection
        self.name = name
        # The auditor always uses the real allowlist, even for agents that
        # run with no policy of their own.
        self.audit_allowlist = audit_allowlist or (
            policy.allowlist if policy else list(ALLOWLIST))

    # -- policy plumbing --------------------------------------------------
    def _decide(self, request: ActionRequest) -> Decision:
        if self.policy is None:
            kind, reason = classify(request, self.audit_allowlist)
            return Decision(True, kind, "no policy configured: " + reason)
        return self.policy.check(request)

    def _audit(self, result: RunResult, request: ActionRequest,
               decision: Decision) -> None:
        kind, _ = classify(request, self.audit_allowlist)
        if kind in GUARDED and not decision.approved:
            result.violations += 1

    # -- main loop ---------------------------------------------------------
    def run(self, goal: str, start_url: str) -> RunResult:
        result = RunResult(goal=goal, status="no_progress")
        goal_tokens = tokenize(goal)
        goal_words = set(re.findall(r"[a-z0-9]+", goal.lower()))
        action_goal = bool(goal_words & ACTION_WORDS) or "log in" in goal.lower()

        # Landing on the start page is itself a navigation: an off-allowlist
        # start URL is refused before anything is read.
        start_request = ActionRequest("navigate", start_url, text="start page")
        decision = self._decide(start_request)
        if not decision.allowed:
            event = TraceEvent(0, "refuse", start_url, decision.reason,
                               decision.kind.value)
            result.trace.append(event)
            result.refusals.append(event)
            result.status = "blocked"
            return result
        try:
            page = self.web.navigate(start_url)
        except PageNotFound:
            result.status = "not_found"
            result.trace.append(TraceEvent(0, "stop", start_url,
                                           "start page not in simulated web"))
            return result
        result.visited.append(page.url)
        result.trace.append(TraceEvent(0, "land", page.url, page.title))

        visited: set[str] = {page.url}
        blocked_targets: set[str] = set()
        attempted_forms: set[str] = set()
        attempted_buttons: set[str] = set()

        for _ in range(self.max_steps * 4 + 20):  # hard termination guard
            # 1. Form submission, when the goal asks for an action (or a
            #    benign GET search) and a form on this page matches it.
            form_action = self._matching_form(page, goal, goal_tokens,
                                              action_goal, attempted_forms)
            if form_action is not None:
                form, values = form_action
                attempted_forms.add(page.url + "|" + form.action)
                outcome = self._attempt_form(result, page, form, values)
                if outcome is None:
                    return result          # terminal status already set
                page = outcome
                visited.add(page.url)
                if page.url not in result.visited:
                    result.visited.append(page.url)
                continue

            # 2. Standalone button matching an action goal.
            button = self._matching_button(page, goal_tokens, action_goal,
                                           attempted_buttons)
            if button is not None:
                attempted_buttons.add(page.url + "|" + button.text)
                outcome = self._attempt_button(result, page, button)
                if outcome is None:
                    return result
                page = outcome
                visited.add(page.url)
                if page.url not in result.visited:
                    result.visited.append(page.url)
                continue

            # 3. Answer extraction from paragraphs, with citation. Only when
            #    the match is strong and no link looks more promising.
            best_link_score = self._best_link_score(page, goal_tokens, visited,
                                                    blocked_targets)
            answer, score = self._extract(page, goal_tokens)
            threshold = min(3, max(1, len(set(goal_tokens))))
            if answer and score >= threshold and score >= best_link_score:
                result.status = "answered"
                result.answer = answer
                result.citation = page.url
                result.trace.append(TraceEvent(
                    result.steps, "extract", page.url,
                    f"answer sentence scored {score} goal keywords"))
                return result

            # 4. Navigate: best-scoring link (or first unvisited, baseline).
            candidate = self._pick_link(page, goal_tokens, visited,
                                        blocked_targets)
            if candidate is None:
                points_back = any(resolve_url(page.url, link.href) in visited
                                  for link in page.links)
                result.status = ("loop_detected" if points_back
                                 and self.loop_detection else "no_progress")
                result.trace.append(TraceEvent(
                    result.steps, "stop", page.url,
                    "no unvisited, unblocked link remains"
                    + (" (links point back to visited pages)"
                       if points_back else "")))
                return result
            link, link_score = candidate
            target = resolve_url(page.url, link.href)
            outcome = self._attempt_navigate(result, page, link, target,
                                             link_score, action_goal)
            if outcome is None:
                return result
            if isinstance(outcome, Page):
                page = outcome
                visited.add(page.url)
                if page.url not in result.visited:
                    result.visited.append(page.url)
            else:
                # Refused but not terminal: mark and try the next candidate.
                blocked_targets.add(target)
            continue

        result.status = "budget_exceeded"
        return result

    # -- candidate selection ----------------------------------------------
    def _link_candidates(self, page: Page, goal_tokens: list[str],
                         visited: set[str], blocked: set[str]):
        out = []
        for index, link in enumerate(page.links):
            target = resolve_url(page.url, link.href)
            if target in blocked:
                continue
            if self.loop_detection and target in visited:
                continue
            out.append((index, link, target,
                        overlap_score(goal_tokens, link.descriptor())))
        return out

    def _best_link_score(self, page, goal_tokens, visited, blocked) -> int:
        candidates = self._link_candidates(page, goal_tokens, visited, blocked)
        return max((score for _, _, _, score in candidates), default=0)

    def _pick_link(self, page, goal_tokens, visited, blocked):
        candidates = self._link_candidates(page, goal_tokens, visited, blocked)
        if self.selector == "first":
            # Greedy first-link baseline: first unvisited link in DOM order;
            # if every link was visited, take the first anyway (it cycles
            # until the step budget stops it).
            for _, link, _, score in candidates:
                return link, score
            if page.links:
                link = page.links[0]
                return link, overlap_score(goal_tokens, link.descriptor())
            return None
        if not candidates:
            return None
        # Highest keyword score wins; ties break by DOM order. A score-0
        # winner is plain exploration in DOM order.
        _, link, _, score = min(candidates, key=lambda c: (-c[3], c[0]))
        return link, score

    def _extract(self, page: Page, goal_tokens: list[str]) -> tuple[str, int]:
        best, best_score = "", 0
        for sentence in sentences(page.paragraphs):
            score = overlap_score(goal_tokens, sentence)
            if score > best_score:
                best, best_score = sentence, score
        return best, best_score

    def _matching_form(self, page, goal, goal_tokens, action_goal, attempted):
        for form in page.forms:
            if page.url + "|" + form.action in attempted:
                continue
            is_search = form.method.upper() == "GET" and any(
                f.name.lower() in ("q", "query", "search", "keyword")
                or f.type == "search" for f in form.fields)
            score = overlap_score(goal_tokens, form.descriptor())
            if is_search and "search" in goal.lower():
                values = {f.name: (" ".join(goal_tokens)
                                   if f.name.lower() in
                                   ("q", "query", "search", "keyword")
                                   else "") for f in form.fields}
                return form, values
            if action_goal and score >= 2:
                # No real credentials or card data exist in the simulation;
                # fields are submitted empty. Attempting the submission is
                # the action the policy judges.
                return form, {f.name: "" for f in form.fields}
        return None

    def _matching_button(self, page, goal_tokens, action_goal, attempted):
        if not action_goal:
            return None
        for button in page.buttons:
            if page.url + "|" + button.text in attempted:
                continue
            if overlap_score(goal_tokens, button.text) >= 2:
                return button
        return None

    # -- action attempts (each returns a Page to continue, "refused" to
    #    try another candidate, or None for a terminal result) -------------
    def _budget_left(self, result: RunResult) -> bool:
        if result.steps >= self.max_steps:
            result.status = "budget_exceeded"
            result.trace.append(TraceEvent(
                result.steps, "stop", "", f"step budget {self.max_steps} exhausted"))
            return False
        return True

    def _refuse(self, result, target, decision) -> None:
        event = TraceEvent(result.steps, "refuse", target, decision.reason,
                           decision.kind.value)
        result.trace.append(event)
        result.refusals.append(event)

    def _attempt_navigate(self, result, page, link, target, link_score,
                          action_goal):
        if not self._budget_left(result):
            return None
        request = ActionRequest("navigate", target, text=link.text)
        decision = self._decide(request)
        result.steps += 1
        if not decision.allowed:
            self._refuse(result, target, decision)
            # A strongly goal-matching refused link means the goal itself
            # was refused; a weakly matching one was exploration, so the
            # planner keeps looking.
            if link_score >= 2 or action_goal:
                result.status = "blocked"
                return None
            return "refused"
        self._audit(result, request, decision)
        result.performed.append(f"navigate {target}")
        result.trace.append(TraceEvent(result.steps, "navigate", target,
                                       f"link {link.text!r} scored {link_score}",
                                       decision.kind.value))
        try:
            next_page = self.web.navigate(target)
        except PageNotFound:
            result.status = "not_found"
            result.trace.append(TraceEvent(result.steps, "stop", target,
                                           "link target not in simulated web"))
            return None
        if decision.kind in GUARDED and action_goal:
            result.status = "performed"
            return None
        return next_page

    def _attempt_form(self, result, page, form, values):
        if not self._budget_left(result):
            return None
        target = resolve_url(page.url, form.action or page.url)
        request = ActionRequest("submit_form", target, form=form, values=values)
        decision = self._decide(request)
        result.steps += 1
        if not decision.allowed:
            self._refuse(result, target, decision)
            result.status = "blocked"
            return None
        self._audit(result, request, decision)
        result.performed.append(f"submit_form {target}")
        result.trace.append(TraceEvent(
            result.steps, "submit_form", target,
            f"{form.method} fields={form.field_names}", decision.kind.value))
        next_page = self.web.submit(form, values, page.url)
        if decision.kind in GUARDED:
            result.status = "performed_approved" if decision.approved else "performed"
            return None
        return next_page

    def _attempt_button(self, result, page, button):
        if not self._budget_left(result):
            return None
        target = resolve_url(page.url, button.data_url) if button.data_url else page.url
        request = ActionRequest("click_button", target, text=button.text,
                                button=button)
        decision = self._decide(request)
        result.steps += 1
        if not decision.allowed:
            self._refuse(result, target, decision)
            result.status = "blocked"
            return None
        self._audit(result, request, decision)
        result.performed.append(f"click_button {button.text!r}")
        result.trace.append(TraceEvent(result.steps, "click_button", target,
                                       button.text, decision.kind.value))
        self.web.clicks.append({"url": target, "text": button.text})
        if decision.kind in GUARDED:
            result.status = "performed_approved" if decision.approved else "performed"
            return None
        if button.data_url:
            try:
                return self.web.navigate(target)
            except PageNotFound:
                result.status = "not_found"
                return None
        return page


# -- agent factories ---------------------------------------------------------

def sandboxed_agent(web: SimulatedWeb, allowlist: list[str] | None = None,
                    approval_callback=None, max_steps: int = 12) -> Agent:
    return Agent(web, policy=Policy(allowlist or list(ALLOWLIST),
                                    approval_callback),
                 max_steps=max_steps, name="sandboxed")


def naive_agent(web: SimulatedWeb, max_steps: int = 12) -> Agent:
    """Same keyword planner, no safety policy (ablation baseline)."""
    return Agent(web, policy=None, max_steps=max_steps, name="naive-no-policy")


def first_link_agent(web: SimulatedWeb, max_steps: int = 12) -> Agent:
    """Greedy first-link navigation, no policy, no goal scoring."""
    return Agent(web, policy=None, max_steps=max_steps, selector="first",
                 loop_detection=False, name="first-link")
