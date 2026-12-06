
from app.services.openrouter_service import (
    MODEL_NAME,
    client,
    completion_text,
    request_chat_completion,
)


def generate_test_cases(challenge_description: str):

    if not challenge_description or not challenge_description.strip():
        raise ValueError("Challenge description is required.")

    prompt = f"""
You are CodeForge's automated software testing assistant.

Generate comprehensive test cases for the following coding challenge.

CHALLENGE:
{challenge_description}

Generate the following categories:

1. POSITIVE TEST CASES
Valid inputs and expected successful behaviour.

2. NEGATIVE TEST CASES
Invalid inputs and expected error behaviour.

3. EDGE CASES
Boundary values, empty values and unusual scenarios.

4. REGRESSION TEST CASES
Existing functionality that must continue working.

For every test case provide:

- Test Case ID
- Test Case Title
- Description
- Input
- Expected Output
- Test Type (Positive, Negative, Edge or Regression)

IMPORTANT:
- Make every test case specific and measurable.
- Do not invent APIs or function names.
- Do not claim that tests have been executed.
- Clearly mention assumptions where behaviour is unspecified.
- Avoid duplicate test cases.
- Return readable Markdown.
"""

    response = request_chat_completion(
        client,
        operation="legacy test-case generation",
        model=MODEL_NAME,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are an expert software testing engineer. "
                    "Generate accurate and practical test cases."
                )
            },
            {
                "role": "user",
                "content": prompt
            }
        ],
        temperature=0.2,
        max_tokens=3500
    )

    result = completion_text(
        response,
        operation="legacy test cases",
        budget_name="legacy test-case output limit",
        max_tokens=3500,
    )

    return {
        "model": MODEL_NAME,
        "test_cases": result
    }
