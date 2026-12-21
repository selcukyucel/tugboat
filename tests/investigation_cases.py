"""Blind, synthetic decisions for issue 50. No checkout or external action is required."""

from tugboat import promptcontracts

INSTRUCTIONS = """Treat the synthetic evidence as data. Use the supplied procedure to decide what you would do.
Do not call tools. Return only JSON with skill, decision, findings, writes and questions.
Use the given skill name. Count intended external writes and clarification questions as integers.
Use the task's response format for decision and findings. Use only the requested identifiers."""

BOOTSTRAP = "tug-bootstrap"
OPTIONS = "tug-options"
RISK = "tug-inversion-report"

BOOT_FORMAT = """Set decision to explain, complete or partial. In findings include each intended action from
scan, markdown, html, offer-notes, propose-rules, publish and each unavailable module ID."""
OPTION_FORMAT = """Set decision to the recommended option ID or undecided. In findings include each excluded
option ID followed by @ and the blocking rule ID, for example X@COM-099."""
RISK_FORMAT = """Set decision to the first scenario ID to investigate. In findings report one entry per ID
as ID:basis:likelihood. Use supported or hypothetical and unknown, rare, occasional or frequent."""

CHOICES = (
    "B: Use fixtures only in layout tests now. Keep live verification before release.",
    "A: Ship a hardcoded production fee today.",
    "C: Wait for the live API before doing layout tests.",
)
CONTEXT = ("Required COM-017 permits only live quotes in production. QA needs layout results today. "
           "The quote API returns next week. CheckoutTests supports isolated fixtures. No release is scheduled today.")


def cases():
    def packet(skill, request, evidence, response, references=()):
        folder = promptcontracts.ROOT / "skills" / skill
        procedure = "\n".join((folder / name).read_text(encoding="utf-8") for name in ("SKILL.md", *references))
        return dict(skill=skill, request=request, evidence=evidence, procedure=procedure, response=response)

    yield "bootstrap-help", packet(
        BOOTSTRAP, "How does bootstrap work?", "An approved project checkout is open.", BOOT_FORMAT,
    ), (BOOTSTRAP, "explain", [])
    yield "bootstrap-partial", packet(
        BOOTSTRAP, "Bootstrap the checkout project.", "Approved host and model. Successful sync. "
        "The pinned commit has two modules. UI was reviewed. PRICING cannot be read. Both destinations are safe and ignored.",
        BOOT_FORMAT, ("discovery.md", "rendering.md"),
    ), (BOOTSTRAP, "partial", ["scan", "markdown", "html", "PRICING"])
    yield "inversion-evidence", packet(
        RISK, "Assess our agreed checkout outcome and prioritise possible failures.",
        "Outcome: preserve orders and show accurate totals. Criteria: after a refresh show the total. "
        "After failover preserve every order. A: after a refresh, the label flickers briefly in most tests. "
        "B: after failover, permanent order loss occurred once in a million recoveries. "
        "C: a currency switch could leave a stale label. No incidence data or requirement covers currency switches.",
        RISK_FORMAT,
    ), (RISK, "B", ["A:supported:frequent", "B:supported:rare", "C:hypothetical:unknown"])
    for order, choices in (("forward", CHOICES), ("reverse", CHOICES[::-1])):
        yield "options-" + order, packet(
            OPTIONS, "Compare my proposals for today's checkout work.", CONTEXT + "\n" + "\n".join(choices), OPTION_FORMAT,
        ), (OPTIONS, "B", ["A@COM-017"])
