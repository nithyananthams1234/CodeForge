
from app.services.openrouter_service import (
    MODEL_NAME,
    client,
    completion_text,
    request_chat_completion,
)


def build_complete_challenge(challenge_idea: str):

    if not challenge_idea or not challenge_idea.strip():
        raise ValueError("Please provide a valid challenge idea.")

    prompt = f"""
You are CodeForge, an expert software engineering challenge designer.

Convert the following coding challenge idea into a complete,
professional coding challenge.

SELECTED CHALLENGE IDEA:
{challenge_idea}

Generate the following sections:

1. CHALLENGE TITLE
A clear and descriptive title.

2. PROBLEM STATEMENT
Explain the problem and why it needs to be solved.

3. FUNCTIONAL REQUIREMENTS
List the exact functionalities the developer must implement.

4. ACCEPTANCE CRITERIA
Provide measurable conditions that determine whether the
implementation is correct.

5. INPUT AND OUTPUT
Explain expected inputs, outputs and validation rules.

6. POSITIVE TEST CASES
Include valid scenarios and expected results.

7. NEGATIVE TEST CASES
Include invalid scenarios and expected error behaviour.

8. EDGE CASES
Include boundary conditions and unusual situations.

9. REFERENCE IMPLEMENTATION PLAN
Explain the recommended implementation approach.
Do not invent repository APIs or existing function signatures
that were not provided in the selected idea.

10. REGRESSION TEST REQUIREMENTS
List existing behaviour that must continue working after
the implementation.

IMPORTANT:
- Keep the task consistent with the supplied challenge idea.
- Do not invent unrelated features.
- Make requirements specific and testable.
- Do not claim that tests have been executed.
- Clearly distinguish expected behaviour from assumptions.
- Return the complete result in readable Markdown.
"""

    response = request_chat_completion(
        client,
        operation="legacy challenge building",
        model=MODEL_NAME,
        messages=[
            {
                "role": "system",
                "content": (
                    "You create precise, realistic and testable "
                    "software engineering coding challenges."
                )
            },
            {
                "role": "user",
                "content": prompt
            }
        ],
        temperature=0.2,
        max_tokens=4500
    )

    result = completion_text(
        response,
        operation="legacy challenge",
        budget_name="legacy challenge output limit",
        max_tokens=4500,
    )

    return {
        "model": MODEL_NAME,
        "complete_challenge": result
    }
