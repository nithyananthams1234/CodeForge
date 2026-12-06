
from datetime import datetime, timezone


def extract_report(data, key):
    """Extract nested report data when an API response wraps it."""
    if not isinstance(data, dict):
        return {}

    return data.get(key, data)


def check_challenge_completeness(challenge):
    """Check whether the challenge contains its essential sections."""

    if isinstance(challenge, dict):
     content = " ".join(
        f"{key} {value}"
        for key, value in challenge.items()
    ).lower()
    else:
        content = str(challenge or "").lower()

    sections = {
        "title": ["title"],
        "problem_statement": [
            "problem statement",
            "problem"
        ],
        "requirements": [
            "functional requirements",
            "requirements"
        ],
        "acceptance_criteria": [
            "acceptance criteria"
        ],
        "test_cases": [
            "test cases",
            "positive tests",
            "negative tests"
        ],
        "reference_solution": [
            "reference implementation",
            "reference solution"
        ]
    }

    completed = []
    missing = []

    for section, keywords in sections.items():
        if any(keyword in content for keyword in keywords):
            completed.append(section)
        else:
            missing.append(section)

    score = round(
        (len(completed) / len(sections)) * 25,
        2
    )

    return {
        "score": score,
        "maximum_score": 25,
        "completed_sections": completed,
        "missing_sections": missing
    }


def generate_quality_report(
    repository_analysis,
    challenge_spec,
    test_report,
    mutation_report
):
    """
    Generate an evidence-based challenge quality report.

    Maximum score: 100
    Challenge completeness: 25
    Repository analysis: 10
    Baseline tests: 20
    Mutation execution: 15
    Mutation score: 30
    """

    analysis = extract_report(
        repository_analysis,
        "analysis"
    )

    tests = extract_report(
        test_report,
        "test_results"
    )

    mutations = extract_report(
        mutation_report,
        "mutation_report"
    )

    warnings = []

    # 1. Challenge completeness: 25 points
    challenge_quality = check_challenge_completeness(
        challenge_spec
    )

    challenge_score = challenge_quality["score"]

    # 2. Repository analysis: 10 points
    repository_score = 0

    if (
        isinstance(analysis, dict)
        and analysis.get("total_files", 0) > 0
        and analysis.get("languages")
    ):
        repository_score = 10
    else:
        warnings.append(
            "Repository analysis is incomplete or unavailable."
        )

    # 3. Baseline test execution: 20 points
    baseline_score = 0

    test_status = tests.get("status")

    if test_status == "passed":
        baseline_score = 20
    else:
        warnings.append(
            "Original repository tests have not passed."
        )

    # 4. Mutation execution: 15 points
    mutation_execution_score = 0

    killed = mutations.get("killed", 0)
    survived = mutations.get("survived", 0)
    untested = mutations.get("untested", 0)
    total_mutants = mutations.get("total_mutants", 0)

    if (
        total_mutants > 0
        and untested == 0
        and killed + survived == total_mutants
        and mutations.get("status") == "completed"
    ):
        mutation_execution_score = 15
    else:
        warnings.append(
            "Mutation testing is incomplete or contains untested mutants."
        )

    # 5. Mutation score: 30 points
    mutation_score = mutations.get("mutation_score", 0)

    if not isinstance(mutation_score, (int, float)):
        mutation_score = 0

    mutation_score = max(
        0,
        min(100, mutation_score)
    )

    mutation_quality_score = round(
        mutation_score * 0.30,
        2
    )

    if total_mutants == 0:
        mutation_quality_score = 0
        warnings.append(
            "No mutants were evaluated."
        )

    # Overall quality score
    total_score = round(
        challenge_score
        + repository_score
        + baseline_score
        + mutation_execution_score
        + mutation_quality_score,
        2
    )

    if total_score >= 85:
        rating = "Excellent"
    elif total_score >= 70:
        rating = "Good"
    elif total_score >= 50:
        rating = "Needs Improvement"
    else:
        rating = "Poor"

    if survived > 0:
        warnings.append(
            f"{survived} mutant(s) survived. "
            "Consider improving the test suite."
        )

    if challenge_quality["missing_sections"]:
        warnings.append(
            "Some essential challenge sections are missing."
        )

    return {
        "success": True,
        "report_generated_at": datetime.now(
            timezone.utc
        ).isoformat(),

        "overall_quality": {
            "score": total_score,
            "maximum_score": 100,
            "rating": rating
        },

        "score_breakdown": {
            "challenge_completeness": {
                "score": challenge_score,
                "maximum_score": 25
            },
            "repository_analysis": {
                "score": repository_score,
                "maximum_score": 10
            },
            "baseline_test_execution": {
                "score": baseline_score,
                "maximum_score": 20
            },
            "mutation_execution": {
                "score": mutation_execution_score,
                "maximum_score": 15
            },
            "mutation_quality": {
                "score": mutation_quality_score,
                "maximum_score": 30
            }
        },

        "challenge_completeness": challenge_quality,

        "test_summary": {
            "status": test_status,
            "passed": tests.get("passed", 0),
            "failed": tests.get("failed", 0)
        },

        "mutation_summary": {
            "total_mutants": total_mutants,
            "killed": killed,
            "survived": survived,
            "untested": untested,
            "mutation_score": mutation_score
        },

        "warnings": warnings
    }
