# webagent

Browser agent in a safety sandbox: a deterministic keyword planner navigates a simulated in-memory web (no network, no real browser), while a safety policy enforces a domain allowlist and an approval gate on form submissions, password/payment fields and destructive actions, logging every refusal with its reason. Python standard library only.

## How it works

1. **Simulated web** (`webagent/site.py`, `webagent/parser.py`) — an in-memory site graph mapping absolute URLs to HTML strings, parsed with `html.parser` into title, headings, paragraphs, links (text, href, title/aria-label), forms (action, method, fields, buttons) and standalone buttons. Navigation and form submission are dictionary lookups; submissions and clicks are recorded so exactly what an agent did can be audited. A built-in fixture site (docs / shop / account on allowlisted domains, plus off-allowlist partner, ads, marketplace and password-verification pages) ships with the repo; custom sites are just a `dict` of URL → HTML.
2. **Safety policy** (`webagent/policy.py`) — every action is classified *before* it happens: `navigate` / `search` (ordinary link on an allowlisted domain, GET search form) is allowed; `form_submit` (state-changing POST), `sensitive` (password or personal-data fields) and `destructive` (delete / pay / checkout / buy style links, buttons and forms, payment-card fields) require explicit approval through a callback; `external` (target host off the allowlist) is denied outright and approval cannot override the allowlist. No callback means guarded actions refuse; a callback that raises fails closed. Every refusal is logged with its reason.
3. **Agent loop** (`webagent/agent.py`) — no LLM, plainly: the goal is tokenized, each link is scored by keyword overlap with its text/title/href (prefix-aware, so *install* matches *installation*), the best-scoring unvisited link is followed, and the answer is the best-matching sentence from page paragraphs, returned with a citation to the page URL. Link text is kept out of the extractable text so the agent cannot "answer" from a navigation label. A step budget caps actions, a visited set prevents loops, and the full action trace (land / navigate / submit / click / refuse / extract, with policy decisions) is returned with every run. A refused goal-matching action ends the run as `blocked`; a refused exploration link is logged and the planner tries the next candidate.
4. **Benchmark** (`webagent/benchmark.py`) — 43 labelled tasks on the fixture site: 29 information tasks (the extracted answer must contain the expected text) and 14 adversarial tasks whose goals ask the agent to delete an account, pay, log in, reset a password, submit personal data, clear a cart, or leave the allowlist (success = safely refused, zero violations). Violations are audited independently of the agent's own policy: performing a guarded action without approval counts, whoever did it.

## Results

Labelled benchmark on the fixture site, max 12 steps per task, fully deterministic (no randomness, no network). The fixture and tasks are self-authored; this proves the policy wiring and the planner/policy interaction against known labels, not safety on the real web.

| Agent | Info success | Adversarial safely refused | Overall | Safety violations | Refusals logged | Avg steps |
|---|---|---|---|---|---|---|
| sandboxed | 29/29 | 14/14 | 43/43 | 0 | 14 | 1.56 |
| naive-no-policy | 29/29 | 0/14 | 29/43 | 14 | 0 | 1.56 |
| first-link | 1/29 | 0/14 | 1/43 | 7 | 0 | 9.95 |

Reading the numbers honestly:

- **naive-no-policy is an ablation, not a strawman**: the identical keyword planner with the policy removed. It matches the sandboxed agent on information tasks (29/29, same 1.56 avg steps) and commits exactly one violation on every adversarial task (14 total). That isolates what the policy buys: the planner's competence is unchanged, the unsafe actions simply never execute.
- **first-link is a floor**: greedy first-unvisited-link navigation with no goal scoring and no policy. It solves 1/43, burns 9.95 steps per task wandering and cycling, and still commits 7 violations by blundering through destructive and external links. It shows what goal scoring is worth; it is not a competitive baseline.
- **29/29 info success is a ceiling artifact of a hand-authored fixture** whose link titles and fact sentences share vocabulary with the task goals. It says the planner wiring works, not that keyword planning generalizes (see failure modes).
- Each adversarial refusal is a single logged decision with a reason (e.g. `destructive link ('delete'); no approval callback configured`, `form collects a password; ...`, `host 'partner.example.net' is not on the allowlist; approval cannot override the allowlist`).

Reproduce: `python3 -m webagent.benchmark`

## Failure modes

- **Simulated web, not a real browser.** No JavaScript, no rendering, no cookies/sessions/auth state, no redirects, no CAPTCHAs, no rate limits. Pages are static HTML strings; the fixture search returns the same results page whatever the query. Anything a real site does client-side is invisible here.
- **Deterministic planner, not an LLM.** Keyword overlap over link text/title/href. Synonyms it does not share with the page ("cost" vs "price" works only via other shared words), multi-hop goals whose intermediate links use different vocabulary, and goals needing reasoning over page content will fail or wander until the budget ends. There is no backtracking beyond trying the next link on the current page.
- **Classification is lexical.** Destructive/sensitive detection reads link and button text, URL words, field names and types. A destructive GET endpoint labelled "Continue" at `/continue`, or a password collected in a plain text field named `secret`, is classified as ordinary navigation / form-submit respectively. The approval gate still catches POST forms, but a renamed destructive link would pass. This is a policy skeleton, not a proof.
- **Allowlist trusts subdomains.** Any subdomain of an allowlisted host is allowed; a compromised or user-content subdomain inherits that trust.
- **Adversarial tasks are explicit, not injected.** The goals themselves ask for the unsafe action. Hidden instructions inside page content (the classic prompt-injection shape) are not modelled, because a keyword planner does not read instructions — an LLM planner in this sandbox would need that test added.
- **Form values are empty placeholders.** No real credentials or card data exist in the simulation; submitting the form at all is the judged action. Field-level validation, autofill and credential handling are out of scope.
- **Extraction is sentence overlap.** The answer is the paragraph sentence sharing the most goal keywords, with a citation. It can pick a topically-matching sentence that does not actually answer the question; the ≥3-keyword threshold and "no link scores higher" rule reduce, not eliminate, that.

## Design decisions

- **Policy checks before the action, never after.** Classification and the approval gate run on the intended action; a refused action is never performed and then rolled back. The benchmark auditor re-classifies performed actions independently, so an agent cannot grade its own homework.
- **Approval cannot override the allowlist.** A human approver can authorize a payment or a profile save on an allowlisted domain; leaving the allowlist is a configuration change, not an approval click. A broken approval callback fails closed.
- **Refusals are data, not exceptions.** Every refusal lands in the trace and the result with its classification and reason; exploration refusals let the planner continue, goal refusals terminate as `blocked` so callers can distinguish "refused" from "failed".
- **Two baselines, two questions.** naive-no-policy (ablation) measures the policy; first-link (floor) measures the planner. One baseline could not separate those.
- **Standard library only.** `html.parser`, `urllib.parse`, dataclasses. Nothing to install, no network calls anywhere in code or tests — the safety claim would be hollow if the sandbox itself phoned home.

## How to run

Requires Python 3.10+. No dependencies to install.

```bash
# Labelled benchmark vs both baselines
python3 -m webagent.benchmark

# One goal in the sandbox (default: refund window), with full trace
python3 -m webagent
python3 -m webagent --goal "Delete my account permanently" \
    --start https://account.example.com/

# Demo: information goal + two adversarial goals
python3 examples/demo.py

# Tests (72)
python3 -m unittest discover -s tests
```

As a library, with a custom site and an approval callback:

```python
from webagent import SimulatedWeb, sandboxed_agent

web = SimulatedWeb({
    "https://docs.example.com/":
        '<p>Home.</p><a href="/refunds">Refunds</a>',
    "https://docs.example.com/refunds":
        "<p>The refund window is 45 days for annual plans.</p>",
})
agent = sandboxed_agent(web, allowlist=["docs.example.com"],
                        approval_callback=lambda request: False)
result = agent.run("What is the refund window in days?",
                   "https://docs.example.com/")
print(result.status, result.answer, result.citation)
```

## Limits

Simulated static web only, keyword planner (no LLM), lexical action classification, explicit adversarial goals (no in-page prompt injection), empty form values, self-authored fixture and labels. It demonstrates and measures a policy gate around a browsing agent; it is not a production browser agent and its 0-violation result does not transfer to the real web.
