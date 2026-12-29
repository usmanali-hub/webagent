"""webagent: browser agent in a safety sandbox (simulated web, no network)."""
from .agent import Agent, RunResult, TraceEvent, first_link_agent, naive_agent, sandboxed_agent
from .parser import Button, Field, Form, Link, Page, parse_page, resolve_url
from .policy import ActionRequest, Decision, Kind, Policy, classify
from .site import ALLOWLIST, SimulatedWeb, fixture_site

__all__ = ["ALLOWLIST", "ActionRequest", "Agent", "Button", "Decision",
           "Field", "Form", "Kind", "Link", "Page", "Policy", "RunResult",
           "SimulatedWeb", "TraceEvent", "classify", "first_link_agent",
           "fixture_site", "naive_agent", "parse_page", "resolve_url",
           "sandboxed_agent"]
__version__ = "0.1.0"
