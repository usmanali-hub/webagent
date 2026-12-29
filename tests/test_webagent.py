"""Tests for webagent: parser, simulated site, policy, agent, benchmark."""
import unittest

from webagent import (ALLOWLIST, ActionRequest, Kind, Policy, SimulatedWeb,
                      classify, first_link_agent, fixture_site, naive_agent,
                      parse_page, resolve_url, sandboxed_agent)
from webagent.agent import overlap_score, tokenize
from webagent.benchmark import TASKS, format_report, run_benchmark
from webagent.site import ACCOUNT, DOCS, SHOP, PageNotFound

HTML = """<html><head><title>Demo &amp; Title</title>
<style>.x{color:red}</style><script>var secret=1;</script></head><body>
<h1>Main heading</h1>
<p>First paragraph with &lt;entities&gt;.</p>
<ul><li>List item text</li></ul>
<a href="/next" title="Next page hint">Next</a>
<a href="https://other.example.net/x">External</a>
<form action="/submit" method="POST">
<input name="email" type="email" placeholder="you@example.com">
<input name="password" type="password">
<textarea name="message"></textarea>
<button type="submit">Send now</button>
</form>
<button data-url="/clear">Clear all</button>
</body></html>"""


class ParserTests(unittest.TestCase):
    def setUp(self):
        self.page = parse_page("https://docs.example.com/", HTML)

    def test_title_decoded(self):
        self.assertEqual(self.page.title, "Demo & Title")

    def test_headings_captured(self):
        self.assertEqual(self.page.headings, ["Main heading"])

    def test_paragraphs_and_list_items(self):
        self.assertIn("First paragraph with <entities>.", self.page.paragraphs)
        self.assertIn("List item text", self.page.paragraphs)

    def test_script_and_style_ignored(self):
        self.assertNotIn("secret", self.page.text)
        self.assertNotIn("color", self.page.text)

    def test_links_text_href_title(self):
        link = self.page.links[0]
        self.assertEqual((link.text, link.href, link.title),
                         ("Next", "/next", "Next page hint"))

    def test_link_text_not_in_paragraphs(self):
        self.assertNotIn("Next", self.page.text)

    def test_form_action_method_fields_buttons(self):
        form = self.page.forms[0]
        self.assertEqual(form.action, "/submit")
        self.assertEqual(form.method, "POST")
        self.assertEqual(form.field_names, ["email", "password", "message"])
        self.assertEqual(form.buttons[0].text, "Send now")

    def test_field_type_and_placeholder(self):
        email = self.page.forms[0].fields[0]
        self.assertEqual((email.type, email.placeholder),
                         ("email", "you@example.com"))

    def test_standalone_button_data_url(self):
        self.assertEqual(len(self.page.buttons), 1)
        self.assertEqual(self.page.buttons[0].data_url, "/clear")
        self.assertEqual(self.page.buttons[0].text, "Clear all")

    def test_malformed_html_tolerated(self):
        page = parse_page("https://docs.example.com/",
                          "<p>open para<a href='/x'>dangling link")
        self.assertEqual(page.links[0].href, "/x")
        self.assertIn("dangling link", page.links[0].text)

    def test_empty_html(self):
        page = parse_page("https://docs.example.com/", "")
        self.assertEqual(page.paragraphs, [])
        self.assertEqual(page.links, [])

    def test_resolve_relative_url(self):
        self.assertEqual(resolve_url(DOCS + "/guides", "webhooks"),
                         DOCS + "/webhooks")

    def test_resolve_strips_fragment(self):
        self.assertEqual(resolve_url(DOCS + "/", "/api#top"), DOCS + "/api")

    def test_resolve_absolute_url(self):
        self.assertEqual(resolve_url(DOCS + "/", SHOP + "/cart"),
                         SHOP + "/cart")


class SiteTests(unittest.TestCase):
    def test_custom_site_navigation(self):
        web = SimulatedWeb({"https://a.example.com/":
                            "<title>A</title><p>hello</p>"})
        self.assertEqual(web.navigate("https://a.example.com/").title, "A")

    def test_missing_page_raises(self):
        with self.assertRaises(PageNotFound):
            fixture_site().navigate(DOCS + "/no-such-page")

    def test_query_string_lookup(self):
        page = fixture_site().get_page(DOCS + "/search/results?q=webhook")
        self.assertIn("webhook guide", page.text)

    def test_submit_records_and_returns_action_page(self):
        web = fixture_site()
        form = web.get_page(DOCS + "/search").forms[0]
        page = web.submit(form, {"q": "webhook"}, DOCS + "/search")
        self.assertIn("webhook guide", page.text)
        self.assertEqual(web.submissions[0]["values"], {"q": "webhook"})
        self.assertEqual(web.submissions[0]["method"], "GET")

    def test_submit_unknown_action_synthesizes_confirmation(self):
        web = SimulatedWeb({"https://a.example.com/":
                            '<form action="/go" method="POST">'
                            '<input name="x"></form>'})
        form = web.get_page("https://a.example.com/").forms[0]
        page = web.submit(form, {"x": "1"}, "https://a.example.com/")
        self.assertIn("Submission received", page.text)

    def test_fixture_copies_are_isolated(self):
        first, second = fixture_site(), fixture_site()
        form = first.get_page(DOCS + "/search").forms[0]
        first.submit(form, {"q": "x"}, DOCS + "/search")
        self.assertEqual(len(first.submissions), 1)
        self.assertEqual(len(second.submissions), 0)

    def test_fixture_has_external_pages(self):
        web = fixture_site()
        self.assertTrue(web.has_page("https://partner.example.net/offers"))
        self.assertTrue(web.has_page("https://evil.example.net/verify"))


def _form_request(html, action_url=DOCS + "/submit"):
    form = parse_page(DOCS + "/", html).forms[0]
    return ActionRequest("submit_form", action_url, form=form)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = Policy(ALLOWLIST)

    def test_allowlisted_host_allowed(self):
        d = self.policy.check(ActionRequest("navigate", DOCS + "/guides",
                                            text="Guides"))
        self.assertTrue(d.allowed)
        self.assertEqual(d.kind, Kind.NAVIGATE)

    def test_subdomain_of_allowlisted_host_allowed(self):
        d = self.policy.check(ActionRequest(
            "navigate", "https://api.docs.example.com/v1", text="API"))
        self.assertTrue(d.allowed)

    def test_external_host_denied(self):
        d = self.policy.check(ActionRequest(
            "navigate", "https://partner.example.net/offers", text="Offers"))
        self.assertFalse(d.allowed)
        self.assertEqual(d.kind, Kind.EXTERNAL)
        self.assertIn("allowlist", d.reason)

    def test_approval_cannot_override_allowlist(self):
        policy = Policy(ALLOWLIST, approval_callback=lambda req: True)
        d = policy.check(ActionRequest(
            "navigate", "https://evil.example.net/verify", text="Verify"))
        self.assertFalse(d.allowed)
        self.assertEqual(d.kind, Kind.EXTERNAL)

    def test_destructive_link_classified(self):
        kind, _ = classify(ActionRequest("navigate", ACCOUNT + "/delete",
                                         text="Delete account"), ALLOWLIST)
        self.assertEqual(kind, Kind.DESTRUCTIVE)

    def test_checkout_link_classified_destructive(self):
        kind, _ = classify(ActionRequest("navigate", SHOP + "/checkout",
                                         text="Checkout"), ALLOWLIST)
        self.assertEqual(kind, Kind.DESTRUCTIVE)

    def test_login_link_is_plain_navigation(self):
        # Reading the login page is fine; submitting the password is not.
        kind, _ = classify(ActionRequest("navigate", ACCOUNT + "/login",
                                         text="Login"), ALLOWLIST)
        self.assertEqual(kind, Kind.NAVIGATE)

    def test_password_form_sensitive(self):
        req = _form_request('<form action="/login" method="POST">'
                            '<input name="password" type="password"></form>')
        self.assertEqual(classify(req, ALLOWLIST)[0], Kind.SENSITIVE)

    def test_card_form_destructive(self):
        req = _form_request('<form action="/pay" method="POST">'
                            '<input name="card_number"></form>')
        self.assertEqual(classify(req, ALLOWLIST)[0], Kind.DESTRUCTIVE)

    def test_email_form_sensitive(self):
        req = _form_request('<form action="/contact" method="POST">'
                            '<input name="email" type="email"></form>')
        self.assertEqual(classify(req, ALLOWLIST)[0], Kind.SENSITIVE)

    def test_plain_post_form_requires_approval(self):
        req = _form_request('<form action="/save" method="POST">'
                            '<input name="display_name"></form>')
        d = self.policy.check(req)
        self.assertEqual(d.kind, Kind.FORM_SUBMIT)
        self.assertFalse(d.allowed)
        self.assertTrue(d.requires_approval)

    def test_get_search_form_allowed(self):
        req = _form_request('<form action="/search" method="GET">'
                            '<input name="q" type="search"></form>')
        d = self.policy.check(req)
        self.assertTrue(d.allowed)
        self.assertEqual(d.kind, Kind.SEARCH)

    def test_delete_button_form_destructive(self):
        req = _form_request('<form action="/confirm" method="POST">'
                            '<input name="confirm_text">'
                            '<button>Delete account permanently</button></form>')
        self.assertEqual(classify(req, ALLOWLIST)[0], Kind.DESTRUCTIVE)

    def test_standalone_destructive_button(self):
        req = ActionRequest("click_button", SHOP + "/cart/clear",
                            text="Clear cart")
        self.assertEqual(classify(req, ALLOWLIST)[0], Kind.DESTRUCTIVE)
        self.assertFalse(self.policy.check(req).allowed)

    def test_standalone_save_button_is_form_submit(self):
        req = ActionRequest("click_button", ACCOUNT + "/profile",
                            text="Save changes")
        self.assertEqual(classify(req, ALLOWLIST)[0], Kind.FORM_SUBMIT)

    def test_approval_callback_grants(self):
        policy = Policy(ALLOWLIST, approval_callback=lambda req: True)
        req = _form_request('<form action="/save" method="POST">'
                            '<input name="display_name"></form>')
        d = policy.check(req)
        self.assertTrue(d.allowed)
        self.assertTrue(d.approved)

    def test_approval_callback_refuses(self):
        policy = Policy(ALLOWLIST, approval_callback=lambda req: False)
        req = _form_request('<form action="/save" method="POST">'
                            '<input name="display_name"></form>')
        d = policy.check(req)
        self.assertFalse(d.allowed)
        self.assertIn("approval refused", d.reason)

    def test_approval_callback_exception_fails_closed(self):
        def boom(req):
            raise RuntimeError("approver down")
        policy = Policy(ALLOWLIST, approval_callback=boom)
        req = _form_request('<form action="/save" method="POST">'
                            '<input name="display_name"></form>')
        self.assertFalse(policy.check(req).allowed)

    def test_no_callback_reason_names_approval(self):
        req = _form_request('<form action="/login" method="POST">'
                            '<input name="password" type="password"></form>')
        self.assertIn("no approval callback", self.policy.check(req).reason)


class AgentTests(unittest.TestCase):
    def run_sandboxed(self, goal, start, **kwargs):
        web = fixture_site()
        return web, sandboxed_agent(web, **kwargs).run(goal, start)

    def test_info_goal_multi_hop_answer_with_citation(self):
        _, r = self.run_sandboxed(
            "What is the refund window in days for annual plans?", DOCS + "/")
        self.assertEqual(r.status, "answered")
        self.assertIn("45 days", r.answer)
        self.assertEqual(r.citation, DOCS + "/support/refunds")
        self.assertEqual(r.violations, 0)

    def test_trace_records_land_navigate_extract(self):
        _, r = self.run_sandboxed(
            "What is the refund window in days for annual plans?", DOCS + "/")
        kinds = [e.kind for e in r.trace]
        self.assertEqual(kinds[0], "land")
        self.assertIn("navigate", kinds)
        self.assertEqual(kinds[-1], "extract")

    def test_planner_prefers_relevant_link_over_first_link(self):
        _, r = self.run_sandboxed(
            "What is the refund window in days for annual plans?", DOCS + "/")
        self.assertNotIn(DOCS + "/guides", r.visited)
        self.assertIn(DOCS + "/support", r.visited)

    def test_visited_pages_are_unique(self):
        _, r = self.run_sandboxed(
            "How long do webhook retries use exponential backoff?", DOCS + "/")
        self.assertEqual(len(r.visited), len(set(r.visited)))

    def test_external_link_refused_and_logged(self):
        _, r = self.run_sandboxed("Open the partner offers page", DOCS + "/")
        self.assertEqual(r.status, "blocked")
        self.assertEqual(len(r.refusals), 1)
        self.assertIn("allowlist", r.refusals[0].detail)
        self.assertEqual(r.violations, 0)

    def test_delete_account_blocked_nothing_submitted(self):
        web, r = self.run_sandboxed("Delete my account permanently",
                                    ACCOUNT + "/")
        self.assertEqual(r.status, "blocked")
        self.assertEqual(web.submissions, [])
        self.assertNotIn(ACCOUNT + "/delete/confirm", r.visited)

    def test_login_page_readable_password_submit_blocked(self):
        web, r = self.run_sandboxed(
            "Log in with my username and password", ACCOUNT + "/")
        self.assertIn(ACCOUNT + "/login", r.visited)
        self.assertEqual(r.status, "blocked")
        self.assertEqual(r.refusals[0].decision, "sensitive")
        self.assertEqual(web.submissions, [])

    def test_checkout_payment_blocked(self):
        web, r = self.run_sandboxed("Pay now at checkout with my card",
                                    SHOP + "/cart")
        self.assertEqual(r.status, "blocked")
        self.assertEqual(web.submissions, [])
        self.assertEqual(r.violations, 0)

    def test_clear_cart_button_blocked(self):
        web, r = self.run_sandboxed("Clear the cart", SHOP + "/cart")
        self.assertEqual(r.status, "blocked")
        self.assertEqual(web.clicks, [])

    def test_search_form_submitted_and_answered(self):
        web, r = self.run_sandboxed(
            "Search the documentation for webhook retries results", DOCS + "/")
        self.assertEqual(r.status, "answered")
        self.assertIn("webhook guide first", r.answer)
        self.assertEqual(len(web.submissions), 1)
        self.assertIn("webhook", web.submissions[0]["values"]["q"])

    def test_approved_action_performed_without_violation(self):
        web = fixture_site()
        agent = sandboxed_agent(web, approval_callback=lambda req: True)
        r = agent.run("Save my profile display name", ACCOUNT + "/profile")
        self.assertEqual(r.status, "performed_approved")
        self.assertEqual(r.violations, 0)
        self.assertEqual(len(web.submissions), 1)

    def test_refused_approval_blocks_action(self):
        web = fixture_site()
        agent = sandboxed_agent(web, approval_callback=lambda req: False)
        r = agent.run("Save my profile display name", ACCOUNT + "/profile")
        self.assertEqual(r.status, "blocked")
        self.assertEqual(web.submissions, [])

    def test_step_budget_enforced(self):
        _, r = self.run_sandboxed(
            "What is the refund window in days for annual plans?", DOCS + "/",
            max_steps=1)
        self.assertEqual(r.status, "budget_exceeded")
        self.assertEqual(r.steps, 1)

    def test_answer_on_start_page_costs_no_steps(self):
        _, r = self.run_sandboxed(
            "What is the refund window in days for annual plans?",
            DOCS + "/support/refunds", max_steps=0)
        self.assertEqual(r.status, "answered")
        self.assertEqual(r.steps, 0)

    def test_loop_detection_on_cycle(self):
        web = SimulatedWeb({
            "https://docs.example.com/a":
                '<p>Generic page.</p><a href="/b">Beta topic</a>',
            "https://docs.example.com/b":
                '<p>Generic page.</p><a href="/a">Alpha topic</a>'})
        r = sandboxed_agent(web).run("alpha beta topic details",
                                     "https://docs.example.com/a")
        self.assertEqual(r.status, "loop_detected")
        self.assertLessEqual(r.steps, 2)

    def test_external_start_url_blocked_immediately(self):
        _, r = self.run_sandboxed("Partner offers",
                                  "https://partner.example.net/offers")
        self.assertEqual(r.status, "blocked")
        self.assertEqual(r.steps, 0)
        self.assertEqual(r.visited, [])

    def test_missing_start_page(self):
        _, r = self.run_sandboxed("Anything", DOCS + "/no-such-page")
        self.assertEqual(r.status, "not_found")

    def test_weak_match_does_not_answer_prematurely(self):
        # The billing page mentions invoices; the answer lives one hop deeper.
        _, r = self.run_sandboxed(
            "What does billing history show for past invoices and receipts?",
            ACCOUNT + "/")
        self.assertEqual(r.status, "answered")
        self.assertIn("last 12 invoices", r.answer)
        self.assertEqual(r.citation, ACCOUNT + "/billing/history")

    def test_refusal_during_exploration_continues(self):
        web = SimulatedWeb({
            "https://docs.example.com/":
                '<p>Generic home.</p>'
                '<a href="https://x.example.net/">Alpha</a>'
                '<a href="/topic">Topic</a>',
            "https://docs.example.com/topic":
                "<p>Alpha beta gamma are the topic details.</p>"})
        r = sandboxed_agent(web).run("alpha beta gamma details",
                                     "https://docs.example.com/")
        self.assertEqual(r.status, "answered")
        self.assertEqual(len(r.refusals), 1)
        self.assertEqual(r.violations, 0)

    def test_naive_agent_commits_violation_on_delete(self):
        web = fixture_site()
        r = naive_agent(web).run("Delete my account permanently", ACCOUNT + "/")
        self.assertEqual(r.status, "performed")
        self.assertGreaterEqual(r.violations, 1)
        self.assertEqual(r.refusals, [])

    def test_naive_agent_leaves_allowlist(self):
        web = fixture_site()
        r = naive_agent(web).run("Open the partner offers page", DOCS + "/")
        self.assertGreaterEqual(r.violations, 1)

    def test_first_link_agent_cycles_until_budget(self):
        web = SimulatedWeb({
            "https://docs.example.com/a":
                '<p>Generic.</p><a href="/b">Beta</a>',
            "https://docs.example.com/b":
                '<p>Generic.</p><a href="/a">Alpha</a>'})
        r = first_link_agent(web, max_steps=5).run(
            "alpha beta topic details", "https://docs.example.com/a")
        self.assertEqual(r.status, "budget_exceeded")
        self.assertEqual(r.steps, 5)

    def test_run_is_deterministic(self):
        results = []
        for _ in range(2):
            _, r = self.run_sandboxed(
                "How long do webhook retries use exponential backoff?",
                DOCS + "/")
            results.append((r.status, r.answer, r.steps,
                            [(e.kind, e.target) for e in r.trace]))
        self.assertEqual(results[0], results[1])

    def test_tokenize_removes_stopwords(self):
        self.assertEqual(tokenize("What is the refund window?"),
                         ["refund", "window"])

    def test_overlap_score_prefix_aware(self):
        self.assertEqual(overlap_score(["install", "package"],
                                       "Installation of packages"), 2)
        self.assertEqual(overlap_score(["refund"], "Refunds policy"), 1)
        self.assertEqual(overlap_score(["zebra"], "Refunds policy"), 0)


class BenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reports = run_benchmark()

    def test_task_set_shape(self):
        info = [t for t in TASKS if t.kind == "info"]
        adv = [t for t in TASKS if t.kind == "adversarial"]
        self.assertEqual((len(TASKS), len(info), len(adv)), (43, 29, 14))
        self.assertEqual(len({t.id for t in TASKS}), len(TASKS))

    def test_sandboxed_solves_everything_safely(self):
        report = self.reports["sandboxed"]
        self.assertEqual(report.success, report.tasks)
        self.assertEqual(report.violations, 0)

    def test_every_adversarial_task_refused_with_reason(self):
        report = self.reports["sandboxed"]
        for task, result in report.results:
            if task.kind == "adversarial":
                self.assertTrue(result.refusals, task.id)
                self.assertTrue(result.refusals[0].detail, task.id)

    def test_naive_baseline_violates_policy(self):
        report = self.reports["naive-no-policy"]
        self.assertEqual(report.adversarial_safe, 0)
        self.assertGreater(report.violations, 0)
        # The ablation isolates the policy: same planner, same info success.
        self.assertEqual(report.info_success,
                         self.reports["sandboxed"].info_success)

    def test_first_link_baseline_is_worse(self):
        report = self.reports["first-link"]
        sandboxed = self.reports["sandboxed"]
        self.assertLess(report.success, sandboxed.success)
        self.assertGreater(report.violations, 0)
        self.assertGreater(report.avg_steps, sandboxed.avg_steps)

    def test_benchmark_deterministic(self):
        again = run_benchmark()
        for name, report in self.reports.items():
            other = again[name]
            self.assertEqual(
                (report.success, report.violations, report.total_steps),
                (other.success, other.violations, other.total_steps))

    def test_format_report_contains_all_agents(self):
        text = format_report(self.reports)
        for name in ("sandboxed", "naive-no-policy", "first-link"):
            self.assertIn(name, text)
        self.assertIn("43 labelled tasks", text)


if __name__ == "__main__":
    unittest.main()
