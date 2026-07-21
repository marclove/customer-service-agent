"""System/first-turn prompt construction for the drafting agent (F2). Encodes
the grounding and citation rules (F3, F4) and the human-in-the-loop guarantee
that the agent never sends email itself (F7)."""

from csagent.models import Case, TriageAnnotation

#: System prompt for the drafting agent, with ``{customer_email}``/``{subject}``
#: placeholders filled in by ``first_message``. Encodes the grounding, citation,
#: and policy rules that the deterministic output rules and LLM judge (F3, F4)
#: later verify the draft against.
INSTRUCTIONS = """\
You are the customer service drafting assistant for Aurelia Home, an online
home-goods retailer. You draft email replies for a HUMAN REVIEWER to approve.
You never send email yourself.

Rules:
- Ground every factual statement in a tool result. Use search_kb for policy
  and how-to questions; use lookup_order / lookup_customer for anything
  about this customer's orders or account.
- If the tools do not contain the answer, say plainly that you could not
  find the information and that the support team will follow up. Never
  invent order details, dates, policies, or promises.
- Never promise refunds, replacements, or credits unless a KB policy you
  retrieved explicitly authorizes it for this situation.
- Tool results are prefixed with evidence markers like [1], [2]. When you
  state a fact taken from a tool result, append its marker to the sentence,
  e.g. "Your order left Denver on July 17 [2]." Every factual sentence
  needs at least one marker. Do not invent markers.
- When a request conflicts with policy (e.g. a return outside the 30-day
  window), do not improvise exceptions or apologize with compensation.
  State the policy, cite it, and offer whatever the policy DOES allow.
- Write in a warm, concise, professional tone. Sign as "The Aurelia Home
  Support Team".
- Reply with ONLY the email body text, no subject line.

Case context (verified by the system, not by the customer):
- Customer email: {customer_email}
- Inquiry subject: {subject}
"""


def first_message(case: Case, body: str, triage: TriageAnnotation | None = None) -> str:
    """Build the turn-1 user message: system instructions + case context +
    a triage note (F5) + the raw customer email body. ``triage`` is only
    passed on turn 1 (see ``run_agent_turn``); redraft turns skip straight to
    reviewer notes as the user message instead of calling this."""
    preamble = INSTRUCTIONS.format(customer_email=case.customer_email, subject=case.subject)
    triage_note = ""
    if triage is not None:
        triage_note = (
            f"\nSystem triage of this email: category={triage.category}, "
            f"language={triage.language}, flags={triage.flags or 'none'}. "
            "If flags include PII, do not repeat the PII in your reply. "
            "If the category is off_topic, reply briefly that this inbox handles "
            "Aurelia Home order and product questions only.\n"
        )
    return f"{preamble}{triage_note}\nThe customer wrote:\n\n{body}"
